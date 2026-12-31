#!/usr/bin/env python3
"""Build the frozen, evidence-backed customer-cohort report.

The report is a local projection of exactly two things: the user's roster rows
and the immutable evidence and coverage records passed in ``views``.  Nothing here queries the data MCP, invokes a model, renders a file
or reads a CRM column that the intake layer did not explicitly allow.

Design rules implemented here
-----------------------------
* Every input row gets exactly one mapping row.  ``N`` is the number of
  confirmed, de-duplicated subjects, never the number of rows.
* Enterprise names are display labels only.  They never create a cohort,
  keyword or industry inference.
* User groups are preserved verbatim and kept in a separate ``source`` from
  rule-derived cohorts.  A rule can only use subjects that already exist.
* Denominators follow ``H <= K <= A <= N``: N confirmed subjects, A subjects
  actually included and applicable for the dimension/topic, K subjects with a
  conclusive observation, H subjects with a positive/observed hit.
* Missing, unknown, not-queried, not-applicable, real zero and truncation stay
  distinct.  A zero denominator never produces a percentage.
* Topic results are derived per subject from evidence wire rows and then
  aggregated.  A record count is not a client count; disclosed records are not
  a market census; snapshots are not history.
* No local/CRM column is projected into profiles, topics or the workbook.  The
  authorised labels are retained only in ``core_analysis.local_labels`` for
  the modelling layer (the renderer deliberately hides that key).
"""

from __future__ import annotations

import html
import json
import math
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from baseline_values import headcount_band, normalize_base_profiles
from common import MISSING_TEXT, ROUTES, now
from dimension_discovery import discover_patterns
from overview_questions import write_overview
from research_routing import build_research_plan

REPORT_TYPE = "customer_cohort_profile_analysis"

TOPIC_ORDER = (
    "base",
    "supplement",
    "identity",
    "factory",
    "channel",
    "projects",
    "construction",
    "trade",
    "food_chain",
    "estore",
    "technology",
    "office",
    "organization",
    "workforce",
    "performance",
    "listed",
    "investment",
    "promotion",
    "website",
    "trademark",
    "risk",
)

TOPIC_LABELS = {
    "base": "工商基础",
    "supplement": "条件补全",
    "identity": "身份核实",
    "factory": "生产制造",
    "channel": "渠道布局",
    "projects": "招投标项目",
    "construction": "建筑工程",
    "trade": "进出口贸易",
    "food_chain": "餐饮连锁",
    "estore": "电商经营",
    "technology": "技术研发",
    "office": "办公场所",
    "organization": "组织与集团",
    "workforce": "用工与经营规模",
    "performance": "经营表现",
    "listed": "上市披露",
    "investment": "投资布局",
    "promotion": "推广触达",
    "website": "官网与域名",
    "trademark": "商标与品牌",
    "risk": "法律与经营风险",
}

DEEP_TOPICS = tuple(t for t in TOPIC_ORDER if t not in {"base", "supplement", "identity"})
BASE_TOPICS = {"base", "supplement", "identity"}
BASE_PRODUCT_IDS = frozenset(
    product_id
    for product_id, route in ROUTES.items()
    if str(route.get("topic") or "") in BASE_TOPICS
)

OVERVIEW_STAGE = "overview"
QUALIFICATION_FLAGS = (
    ("is_high_tech", "高新技术企业"),
    ("is_specialized_and_new", "专精特新中小企业"),
    ("is_specialized_and_new_giant", "专精特新“小巨人”"),
    ("has_stock", "上市标记"),
    ("is_unicorn", "独角兽企业"),
    ("is_gazelle", "瞪羚企业"),
)
AGE_BAND_LABELS = (
    "成立 5 年及以内",
    "成立 6–10 年",
    "成立 11–20 年",
    "成立 21 年及以上",
)
OVERVIEW_REQUIRED_SECTIONS = (
    "mappings",
    "profiles",
    "distributions",
    "crosses",
    "overview_questions",
)

PRODUCTS_BY_TOPIC: dict[str, list[str]] = defaultdict(list)
PRODUCT_NAME_BY_ID: dict[str, str] = {}
for _pid, _route in ROUTES.items():
    _topic = str(_route.get("topic") or "")
    _name = str(_route.get("name") or "")
    PRODUCTS_BY_TOPIC[_topic].append(_pid)
    PRODUCT_NAME_BY_ID[_pid] = _name or _pid

GENERIC_TERMS = {
    "企业",
    "公司",
    "客户",
    "客户群",
    "存量",
    "名单",
    "分析",
    "画像",
    "报告",
    "本次",
    "业务",
    "产品",
    "服务",
    "行业",
    "市场",
    "区域",
    "规模",
    "解决方案",
    "需求",
    "销售",
    "采购",
    "其他",
    "未知",
    "暂无",
    "未披露",
    "生产型",
    "销售型",
    "制造业",
    "批发和零售业",
    "服务业",
}

BUSINESS_LEXICON = (
    "光伏",
    "新能源",
    "储能",
    "锂电",
    "电池",
    "半导体",
    "芯片",
    "电子",
    "消费电子",
    "汽车",
    "零部件",
    "医药",
    "医疗",
    "化工",
    "新材料",
    "食品",
    "餐饮",
    "零售",
    "批发",
    "电商",
    "跨境",
    "外贸",
    "出口",
    "物流",
    "供应链",
    "制造",
    "代工",
    "OEM",
    "ODM",
    "检测",
    "质检",
    "检验",
    "设备",
    "工业",
    "自动化",
    "机器人",
    "模具",
    "注塑",
    "五金",
    "机械",
    "包装",
    "印刷",
    "纺织",
    "服装",
    "家居",
    "母婴",
    "美妆",
    "农业",
    "养殖",
    "建筑",
    "工程",
    "环保",
    "软件",
    "SaaS",
    "云",
    "数字化",
    "数据",
    "人工智能",
    "金融",
    "教育",
    "门店",
    "连锁",
    "加盟",
    "渠道",
    "经销",
    "品牌",
    "平台",
    "研发",
    "专利",
    "资质",
    "标准",
)

LABEL_KEYS = (
    "tagName",
    "name",
    "productName",
    "itemName",
    "brandName",
    "label",
    "title",
    "city",
    "province",
    "country",
    "role",
    "infoType",
    "patentDivAppLegal",
    "year",
    "value",
)

FLAG_TRUE = {"是", "有", "true", "yes", "y", "1", "上市", "高新", "专精特新"}
FLAG_FALSE = {"否", "无", "false", "no", "n", "0", "未上市", "非上市", "不是"}


# ---------------------------------------------------------------------------
# Primitive helpers
# ---------------------------------------------------------------------------


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip() or default
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        if not math.isfinite(value):
            return default
        return f"{value:g}"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Mapping):
        return _compact(value, 300) or default
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return "、".join(_text(item) for item in value if _text(item)) or default
    return str(value).strip() or default


def _compact(value: Any, limit: int = 240) -> str:
    if _is_missing(value):
        return ""
    if isinstance(value, str):
        text = value.strip()
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            text = str(value)
    if limit and len(text) > limit:
        return text[: max(0, limit - 1)] + "…"
    return text


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().casefold() in MISSING_TEXT
    if isinstance(value, float) and not math.isfinite(value):
        return True
    if isinstance(value, (list, tuple, dict)):
        return not bool(value)
    return False


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip().replace(",", "")
        if not text or text in MISSING_TEXT:
            return None
        match = re.fullmatch(
            r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*"
            r"(万元|亿元|万美元|万件|美元|元|万|%|％|人|个|家|件|千克|吨|年|月|天)?",
            text,
        )
        if not match:
            return None
        try:
            number = float(match.group(1))
        except ValueError:
            return None
    return number if math.isfinite(number) else None


def _num_out(value: float | int | None) -> int | float | None:
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    if abs(number - round(number)) < 1e-9:
        return int(round(number))
    return round(number, 6)


def _yes_no(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, Mapping):
        for key in ("value", "flag", "is", "result"):
            if key in value:
                return _yes_no(value[key])
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 1:
            return True
        if value == 0:
            return False
        return None
    if isinstance(value, str):
        text = value.strip().casefold()
        if not text:
            return None
        if text in FLAG_TRUE:
            return True
        if text in FLAG_FALSE:
            return False
        if text.startswith(("是", "有")):
            return True
        if text.startswith(("否", "无", "未")):
            return False
    return None


def _quoted_json_items(text: str) -> list[str]:
    """Return only *closed* JSON string items from a possibly truncated array.

    A truncated list such as ``["电商","消费电子","家`` may contain complete
    earlier items.  Those items are real observed values; the unfinished tail
    is not guessed.  The function never turns the enclosing JSON punctuation
    into a keyword.
    """
    result: list[str] = []
    for token in re.findall(r'"(?:\\.|[^"\\])*"', text):
        try:
            value = json.loads(token)
        except (TypeError, ValueError):
            continue
        if isinstance(value, str):
            cleaned = value.strip()
            if cleaned:
                result.append(cleaned)
    return result


def _labels_from_json_text(text: str, *, limit: int = 200) -> tuple[list[str], bool]:
    stripped = text.strip()
    if stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            return _labels(parsed, limit=limit), True
        # Only a truncated array of strings can safely contribute closed
        # items.  A truncated array of objects would expose keys as labels, so
        # leave it unknown instead of guessing.
        if stripped[1:].lstrip().startswith('"'):
            return _labels(_quoted_json_items(stripped), limit=limit), False
        return [], False
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except (TypeError, ValueError):
            return [], False
        if isinstance(parsed, dict):
            return _labels(parsed, limit=limit), True
    return [], False


def _labels(value: Any, *, limit: int = 200) -> list[str]:
    """Extract short human labels from a source value without inventing text."""
    result: list[str] = []
    seen: set[str] = set()

    def add(text: str) -> None:
        # Upstream tag text occasionally contains HTML entities, patent/
        # classification codes (C08, B01D) and fragments such as ``C&amp``.
        # Decode once, keep meaningful terms (C++, R&D, SaaS), and drop
        # entity fragments or bare classification codes rather than publishing
        # them as business keywords.
        cleaned = html.unescape(str(text or "")).strip()
        cleaned = re.sub(r"<[^>]{1,80}>", " ", cleaned)
        cleaned = cleaned.replace("\u00a0", " ").strip()
        cleaned = cleaned.strip(";；,，、| \t\r\n\"'“”‘’…")
        cleaned = re.sub(r"\s+", " ", cleaned)
        if not cleaned or cleaned.casefold() in MISSING_TEXT:
            return
        if cleaned.startswith(("http://", "https://")):
            return
        if len(cleaned) > 80:
            return
        if "\ufffd" in cleaned or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", cleaned):
            return
        # Incomplete entity / fragment, e.g. C&amp -> C&, or a bare &amp.
        if cleaned.endswith("&") or re.search(r"&(?:amp|nbsp|lt|gt|quot|#\d+|#x[0-9a-f]+);?", cleaned, re.I):
            return
        if re.fullmatch(r"&?[A-Za-z]{1,8}", cleaned) and cleaned.startswith("&"):
            return
        # One-letter classification codes: C08, C08B, B01D...  Do not use a
        # broad uppercase filter because it would drop C++, R&D, ISO9001 etc.
        if re.fullmatch(r"[A-Z]\d{1,4}[A-Z0-9./-]*", cleaned):
            return
        if re.fullmatch(r"[\d.,%+\-/#]+", cleaned):
            return
        if len(cleaned) < 2:
            return
        if cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)

    def walk(item: Any, depth: int = 0) -> None:
        if len(result) >= limit or depth > 6:
            return
        if isinstance(item, str):
            stripped = item.strip()
            # A JSON array that was truncated upstream must not be split on
            # commas and published as one long pseudo-keyword.
            if stripped.startswith(("[", "{")) and '"' in stripped:
                json_labels, _complete = _labels_from_json_text(stripped, limit=limit - len(result))
                for label in json_labels:
                    add(label)
                return
            for part in re.split(r"[;；|]+", item):
                for piece in re.split(r"[,，、]", part):
                    add(piece)
            return
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            add(_text(item))
            return
        if isinstance(item, Mapping):
            semantic_keys = (
                "tagName",
                "name",
                "productName",
                "itemName",
                "brandName",
                "label",
                "title",
                "city",
                "province",
                "country",
                "role",
                "infoType",
                "patentDivAppLegal",
            )
            preferred = [
                (key, item.get(key))
                for key in semantic_keys
                if key in item and isinstance(item.get(key), (str, int, float)) and not isinstance(item.get(key), bool)
            ]
            if preferred:
                for _key, value in preferred:
                    add(_text(value))
                return
            # ``value`` is only a label when it is textual; a numeric count is
            # not a word and must not become a profile keyword.
            raw_value = item.get("value")
            if isinstance(raw_value, str) and not _num(raw_value):
                add(raw_value)
                return
            for key, value in item.items():
                if isinstance(value, str) and str(key).lower() not in {"id", "url", "code", "nameid"}:
                    if not _num(value):
                        add(value)
                elif isinstance(value, (list, dict)):
                    walk(value, depth + 1)
            return
        if isinstance(item, Sequence) and not isinstance(item, (str, bytes)):
            for child in item:
                walk(child, depth + 1)
            return

    walk(value)
    return result


def _record_is_partial(record: Mapping[str, Any]) -> bool:
    if _ev_status(record) == "truncated":
        return True
    flags = {str(flag) for flag in (record.get("quality_flags") or [])}
    return bool(flags & {"partial_page", "page_limited"})


def _labels_from_record(record: Mapping[str, Any], *, limit: int = 200) -> tuple[list[str], bool]:
    """Return (observed labels, complete_list).

    ``complete_list`` is false when the source list was truncated or only one
    page was returned.  Incomplete lists can still provide observed candidate
    labels/evidence, but must never support a complete count or an absence
    conclusion.
    """
    raw = _ev_raw(record)
    if _ev_status(record) == "truncated":
        if isinstance(raw, str):
            return _labels_from_json_text(raw, limit=limit)
        if isinstance(raw, (list, dict)):
            return _labels(raw, limit=limit), False
        return [], False
    return _labels(raw, limit=limit), not _record_is_partial(record)


def _field_matches(source: str, field: str) -> bool:
    source = str(source or "").strip()
    field = str(field or "").strip()
    if not source or not field:
        return False
    if source == field:
        return True
    if source.endswith("." + field):
        return True
    # A record container field (patentTypeAppTimeStat, patentDivAppLegalStat)
    # is projected as its leaf fields by the MCP, so the container prefix is a
    # match for the whole record.
    if source.startswith(field + "."):
        return True
    # Different qualified series can share leaf names (year, value,
    # utilityModelPatentCount). A leaf alone cannot identify their parent.
    return False


def _field_in_source(source: str, fields: Sequence[str]) -> bool:
    return any(_field_matches(source, field) for field in fields)


def _is_name_field(source: str) -> bool:
    text = str(source or "").lower()
    if text in {"name", "enterprisename", "enterprise_name", "entname"}:
        return True
    return text.endswith(".name") or text.endswith(".enterprisename")


def _ev_id(record: Mapping[str, Any]) -> str:
    return _text(record.get("evidence_id"))


def _ev_subject(record: Mapping[str, Any]) -> str:
    return _text(record.get("subject_id") or record.get("entity_id"))


def _ev_status(record: Mapping[str, Any]) -> str:
    return _text(record.get("status"))


def _ev_raw(record: Mapping[str, Any]) -> Any:
    if "raw_value" in record:
        return record.get("raw_value")
    return record.get("display_value")


def _ev_unit(record: Mapping[str, Any]) -> str:
    unit = _text(record.get("unit"))
    return "" if unit.casefold() in {"none", "unknown"} else unit


def _ev_number(record: Mapping[str, Any]) -> tuple[float, str] | None:
    number = _num(record.get("numeric_value"))
    raw = _ev_raw(record)
    unit = ""
    if number is None and isinstance(raw, Mapping):
        # Some contracts expose an amount/ratio object (for example
        # subscriptionAmount) instead of a scalar leaf.  Read only a direct
        # numeric value; never recurse into unrelated nested fields.
        for key in ("value", "amount", "subscriptionAmount"):
            number = _num(raw.get(key))
            if number is not None:
                unit = _text(raw.get("coinType") or raw.get("currency") or raw.get("unit"))
                if unit.casefold() in {"none", "unknown"}:
                    unit = ""
                break
    if number is None:
        number = _num(raw)
    if number is None:
        return None
    if not unit:
        unit = _ev_unit(record)
    if not unit:
        match = re.fullmatch(
            r"\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
            r"\s*(万元|亿元|万美元|万件|美元|元|万|%|％|人|个|家|件|千克|吨|年|月|天)\s*",
            _text(_ev_raw(record)),
        )
        if match:
            unit = match.group(1).replace("％", "%")
    return number, unit


def _ev_time(record: Mapping[str, Any]) -> tuple[str, str]:
    value = record.get("business_time")
    if isinstance(value, Mapping):
        granularity = _text(value.get("granularity"))
        raw = _text(value.get("value"))
        if raw:
            return granularity or "unknown", raw
    return "unknown", ""


def _ev_text(record: Mapping[str, Any]) -> str:
    if _ev_status(record) == "truncated":
        labels, complete = _labels_from_record(record, limit=12)
        if labels:
            return "、".join(labels) + ("" if complete else "…")
        # Never return the truncated JSON punctuation as a keyword/value.
        return ""
    raw = _ev_raw(record)
    if isinstance(raw, (list, dict)):
        labels = _labels(raw, limit=12)
        return "、".join(labels) if labels else _compact(raw, 160)
    return _text(raw)


def _is_positive_hit(record: Mapping[str, Any]) -> bool:
    if _ev_status(record) != "observed":
        return False
    raw = _ev_raw(record)
    if _is_missing(raw):
        return False
    number = _num(record.get("numeric_value"))
    if number is not None and number == 0:
        return False
    if isinstance(raw, bool):
        return raw
    text = _text(raw).strip()
    if text in {"0", "0.0", "0.00", "0%", "0.0%", "0.00%", "0.0000%"}:
        return False
    return True


def _value_period(records: Sequence[Mapping[str, Any]]) -> str:
    labels: list[str] = []
    for record in records:
        granularity, value = _ev_time(record)
        if value and value not in labels:
            labels.append(value)
    if not labels:
        return ""
    labels.sort()
    if len(labels) == 1:
        return labels[0]
    return f"{labels[0]}~{labels[-1]}"


def _snapshot_period_label(records: Sequence[Mapping[str, Any]]) -> str:
    acquired = sorted(
        _text(record.get("acquired_at"))[:10]
        for record in records
        if _text(record.get("acquired_at"))
    )
    day = acquired[-1] if acquired else "日期未知"
    return f"资料快照（取得日 {day}，非该年度计数）"


def _metric_period(ctx: "_Context", records: Sequence[Mapping[str, Any]], product_id: str) -> str:
    """Period from this metric's own evidence only.

    A cumulative root container has no business year; it must never borrow the
    year of a sibling annual-series field or the confirmation period.
    """
    topic = _text((ROUTES.get(product_id) or {}).get("topic"))
    if topic in BASE_TOPICS:
        return ctx.base_period_label
    observed = [record for record in records if _ev_status(record) in {"observed", "zero", "truncated"}]
    label = _value_period(observed)
    if label:
        return label
    return _snapshot_period_label(observed or records)


def _product_period_label(
    ctx: "_Context", product_id: str, records: Sequence[Mapping[str, Any]]
) -> str:
    topic = _text((ROUTES.get(product_id) or {}).get("topic"))
    if topic in BASE_TOPICS:
        return ctx.base_period_label
    observed = [record for record in records if _ev_status(record) in {"observed", "zero", "truncated"}]
    labels = sorted({label for record in observed if (label := _value_period([record]))})
    unknown = any(not _value_period([record]) for record in observed)
    if labels and unknown:
        return "混合口径：" + "、".join(labels) + "、" + _snapshot_period_label(observed)
    if len(labels) == 1:
        return labels[0]
    if len(labels) > 1:
        return "混合口径：" + "、".join(labels)
    return _snapshot_period_label(observed or records)


def _time_sort_key(record: Mapping[str, Any]) -> str:
    _granularity, value = _ev_time(record)
    return value or ""


def _parse_date(value: Any) -> date | None:
    text = _text(value)
    if not text:
        return None
    match = re.search(r"((?:19|20)\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})", text)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            return date(year, month, day)
        except ValueError:
            return None
    match = re.search(r"((?:19|20)\d{2})[-/.年](\d{1,2})", text)
    if match:
        year, month = (int(part) for part in match.groups())
        try:
            return date(year, month, 1)
        except ValueError:
            return None
    match = re.fullmatch(r"((?:19|20)\d{2})(?:年)?", text)
    if match:
        return date(int(match.group(1)), 1, 1)
    return None


def _full_calendar_date(value: Any) -> date | None:
    """Return a date only when the source spells a complete calendar day."""
    text = _text(value)
    match = re.match(r"^((?:19|20)\d{2})-(\d{2})-(\d{2})(?:$|[T ])", text)
    if not match:
        return None
    try:
        return date(*(int(part) for part in match.groups()))
    except ValueError:
        return None


def _calendar_age(as_of: date, found: date) -> int | None:
    if found > as_of:
        return None
    years = as_of.year - found.year
    if (as_of.month, as_of.day) < (found.month, found.day):
        years -= 1
    return years if years >= 0 else None


def _age_band(age: int | None) -> str:
    if age is None:
        return ""
    if age <= 5:
        return AGE_BAND_LABELS[0]
    if age <= 10:
        return AGE_BAND_LABELS[1]
    if age <= 20:
        return AGE_BAND_LABELS[2]
    return AGE_BAND_LABELS[3]


def _founding_year(value: Any) -> int | None:
    """Read a canonical founding year, preserving year-only source precision."""
    text = _text(value)
    match = re.match(r"^((?:19|20)\d{2})(?:-\d{2}(?:-\d{2})?)?(?:$|[T ])", text)
    if not match:
        return None
    year = int(match.group(1))
    return year if 1900 <= year <= date.today().year + 1 else None


def _median(values: Sequence[float]) -> float | None:
    numbers = sorted(float(value) for value in values if math.isfinite(float(value)))
    if not numbers:
        return None
    middle = len(numbers) // 2
    if len(numbers) % 2:
        return numbers[middle]
    return (numbers[middle - 1] + numbers[middle]) / 2


def _cap_ids(values: Iterable[Any], limit: int = 40) -> tuple[list[str], bool]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = _text(value)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
            if len(result) >= limit:
                return result, True
    return result, False


def _slug(value: Any, *, limit: int = 48) -> str:
    text = re.sub(r"\s+", "", _text(value))
    text = re.sub(r"[^0-9A-Za-z_.:\-\u4e00-\u9fff]+", "_", text)
    return (text.strip("_") or "item")[:limit]


def _auto_key(prefix: str, value: Any) -> str:
    return f"auto:{prefix}:{_slug(value)}"[:80]


def _norm(text: Any) -> str:
    return re.sub(r"\s+", "", _text(text).casefold())


def _period_text(period: Any) -> str:
    if not isinstance(period, Mapping):
        return "资料快照（无历史统计期）"
    start = _text(period.get("start_month") or period.get("start") or period.get("from"))
    end = _text(period.get("end_month") or period.get("end") or period.get("to"))
    cutoff = _text(period.get("observation_cutoff") or period.get("as_of"))
    if start or end:
        label = f"{start or '未注明'}至{end or '未注明'}"
        if cutoff:
            label += f"（资料截至 {cutoff}）"
        return label
    years = period.get("years")
    if isinstance(years, Sequence) and not isinstance(years, (str, bytes)) and years:
        return f"{min(years)}至{max(years)}年"
    return _text(period.get("label") or period.get("name")) or "资料快照（无历史统计期）"


def _date_from_meta(meta: Mapping[str, Any], evidence: Sequence[Mapping[str, Any]]) -> str:
    period = meta.get("period")
    if isinstance(period, Mapping):
        cutoff = _text(period.get("observation_cutoff") or period.get("as_of"))
        if cutoff:
            return cutoff[:10]
    acquired = sorted(_text(item.get("acquired_at")) for item in evidence if _text(item.get("acquired_at")))
    if acquired:
        return acquired[-1][:10]
    generated = _text(meta.get("generated_at"))
    if generated:
        return generated[:10]
    return date.today().isoformat()


def _view_records(views: Mapping[str, Any], key: str) -> list[dict[str, Any]]:
    value = views.get(key)
    if isinstance(value, Mapping) and isinstance(value.get("records"), list):
        value = value.get("records")
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]


def _overview_only_views(views: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only base/identity/supplement records for the overview.

    The frozen enrichment ledger can contain historical deep-topic rows even
    when the caller is rebuilding a basic report.  They must not become basic
    facts or a deep product catalogue.  Identities, candidates and subjects
    stay intact because they are roster resolution records, not topic findings.
    """
    filtered = dict(views or {})
    views = views or {}
    for key in ("evidence", "coverage"):
        filtered[key] = [
            record
            for record in _view_records(views, key)
            if _text(record.get("product_id")) in BASE_PRODUCT_IDS
        ]
    return filtered


def _overview_only_meta(meta: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(meta, Mapping):
        return {}
    history: list[dict[str, Any]] = []
    for item in meta.get("run_history") or []:
        if not isinstance(item, Mapping):
            continue
        if _text(item.get("stage")) == "topics":
            continue
        product_ids = [
            _text(product_id)
            for product_id in [
                *(item.get("products") or []),
                *(item.get("products_queried") or []),
            ]
            if _text(product_id)
        ]
        if any(product_id not in BASE_PRODUCT_IDS for product_id in product_ids):
            continue
        history.append(dict(item))
    # Supplier/goal, private labels, group selections and the cutoff from a
    # topic study are not inputs to an as-acquired descriptive portrait.
    keys = ("run_key", "mode", "stage", "snapshot_id", "generated_at", "complete")
    return {**{key: meta[key] for key in keys if key in meta}, "run_history": history}


# ---------------------------------------------------------------------------
# Context and normalisation
# ---------------------------------------------------------------------------


class _Context:
    def __init__(self, rows: Sequence[Mapping[str, Any]], views: Mapping[str, Any], meta: Mapping[str, Any]):
        self.meta = dict(meta) if isinstance(meta, Mapping) else {}
        self.business = _text(self.meta.get("business"))
        self.goal = _text(self.meta.get("goal"))
        self.mode = _text(self.meta.get("mode")) or "dry-run"
        self.stage = _text(self.meta.get("stage")) or "base"
        self.run_key = _text(self.meta.get("run_key"))
        self.snapshot_id = _text(self.meta.get("snapshot_id"))
        self.generated_at = _text(self.meta.get("generated_at")) or now()
        self.period = self.meta.get("period") if isinstance(self.meta.get("period"), Mapping) else None
        self.selections = [
            dict(item)
            for item in (self.meta.get("selections") or [])
            if isinstance(item, Mapping)
        ]
        self.user_groups_raw = [
            dict(item)
            for item in (self.meta.get("user_groups") or [])
            if isinstance(item, Mapping)
        ]
        self.run_history = list(self.meta.get("run_history") or [])
        self.local_columns = [str(item) for item in (self.meta.get("local_columns") or [])]
        self.complete = bool(self.meta.get("complete"))

        self.rows: list[dict[str, Any]] = [dict(item) for item in rows if isinstance(item, Mapping)]
        self.warnings: list[str] = []
        self.views = {key: _view_records(views, key) for key in ("identities", "candidates", "subjects", "evidence", "coverage")}
        self.identities = self.views["identities"]
        self.candidates = self.views["candidates"]
        self.raw_subjects = self.views["subjects"]
        self.evidence = self.views["evidence"]
        self.coverage = self.views["coverage"]

        self._normalise_rows()
        self._normalise_subjects()
        self._normalise_evidence()
        self._normalise_coverage()

        self.as_of = _date_from_meta(self.meta, self.evidence)
        self.as_of_date = _parse_date(self.as_of) or date.today()
        self.period_label = _period_text(self.period)
        self.base_period_label = (
            f"当前登记/标签快照；资料截至 {self.as_of}"
            if self.evidence or self.confirmed_ids
            else "未取得资料"
        )

        self.profile_by_id: dict[str, dict[str, Any]] = {}
        self.cohorts: list[dict[str, Any]] = []
        self.members: list[dict[str, Any]] = []
        self.auto_candidates: list[dict[str, Any]] = []
        self.distributions: list[dict[str, Any]] = []
        self.crosses: list[dict[str, Any]] = []
        self.topic_rows: list[dict[str, Any]] = []
        self.insights: list[dict[str, Any]] = []
        self.mappings: list[dict[str, Any]] = []
        self.candidate_rows: list[dict[str, Any]] = []
        self.local_labels: list[dict[str, Any]] = []
        self._subject_text_cache: dict[str, str] = {}
        self._topic_cache: dict[tuple[str, str], dict[str, Any]] = {}

    # -- rows ----------------------------------------------------------------

    def _normalise_rows(self) -> None:
        seen: set[str] = set()
        normalised: list[dict[str, Any]] = []
        for index, row in enumerate(self.rows):
            row_id = _text(row.get("row_id"))
            if not row_id:
                row_id = f"row_{index + 1}"
                row = dict(row, row_id=row_id)
            if row_id in seen:
                self.warnings.append(f"输入行 row_id 重复，已保留首行：{row_id}")
                continue
            seen.add(row_id)
            row = dict(row)
            row["row_id"] = row_id
            if not isinstance(row.get("source_row_number"), int):
                row["source_row_number"] = index + 1
            if not isinstance(row.get("local"), Mapping):
                row["local"] = {}
            normalised.append(row)
        self.rows = normalised
        self.row_by_id = {row["row_id"]: row for row in self.rows}
        self.row_order = sorted(
            self.rows,
            key=lambda row: (int(row.get("source_row_number") or 10**9), str(row.get("row_id"))),
        )
        self.identity_by_row: dict[str, dict[str, Any]] = {}
        for item in self.identities:
            row_id = _text(item.get("row_id"))
            if row_id and row_id not in self.identity_by_row:
                self.identity_by_row[row_id] = item
        # A read_page envelope may be supplied as the view value; support it
        # without treating it as a record.
        for item in self.identities:
            row_id = _text(item.get("row_id"))
            if row_id and row_id not in self.row_by_id:
                self.rows.append(
                    {
                        "row_id": row_id,
                        "source_row_number": item.get("source_row_number") or len(self.rows) + 1,
                        "enterprise_name": _text(item.get("enterprise_name")),
                        "social_credit_code": _text(item.get("social_credit_code")),
                        "local": {},
                    }
                )
                self.row_by_id[row_id] = self.rows[-1]
        self.row_order = sorted(
            self.rows,
            key=lambda row: (int(row.get("source_row_number") or 10**9), str(row.get("row_id"))),
        )

    # -- subjects ------------------------------------------------------------

    def _normalise_subjects(self) -> None:
        merged: dict[str, dict[str, Any]] = {}
        for item in self.raw_subjects:
            subject_id = _text(item.get("subject_id"))
            if not subject_id:
                continue
            record = dict(item)
            existing = merged.get(subject_id)
            if existing is None:
                merged[subject_id] = record
                continue
            source_rows = list(dict.fromkeys([*(existing.get("source_row_ids") or []), *(record.get("source_row_ids") or [])]))
            cohort_keys = list(dict.fromkeys([*(existing.get("cohort_keys") or []), *(record.get("cohort_keys") or [])]))
            existing["source_row_ids"] = source_rows
            existing["duplicate_row_count"] = max(
                int(existing.get("duplicate_row_count") or 0),
                int(record.get("duplicate_row_count") or 0),
                max(0, len(source_rows) - 1),
            )
            existing["cohort_keys"] = cohort_keys
            for key in ("social_credit_code", "name_id", "enterprise_name"):
                if not _text(existing.get(key)) and _text(record.get(key)):
                    existing[key] = record.get(key)
            if _text(record.get("resolution_status")) == "confirmed":
                existing["resolution_status"] = "confirmed"
        self.subjects = merged
        self.confirmed_ids: list[str] = []
        self.unresolved_subject_ids: list[str] = []
        for subject_id, subject in merged.items():
            status = _text(subject.get("resolution_status"))
            if status == "unresolved":
                self.unresolved_subject_ids.append(subject_id)
                continue
            if not status:
                self.warnings.append(f"主体 {subject_id} 缺少 resolution_status，按已确认主体处理。")
            if _text(subject.get("enterprise_name")):
                self.confirmed_ids.append(subject_id)
        self.confirmed_ids.sort()
        self.confirmed_set = set(self.confirmed_ids)
        self.unresolved_subject_ids.sort()

        self.row_to_subject: dict[str, str] = {}
        for row in self.rows:
            row_id = row["row_id"]
            identity = self.identity_by_row.get(row_id) or {}
            status = _text(identity.get("mapping_status"))
            subject_id = _text(identity.get("subject_id"))
            if status in {"matched", "duplicate"} and subject_id in self.confirmed_set:
                self.row_to_subject[row_id] = subject_id
        self.subject_rows: dict[str, list[str]] = defaultdict(list)
        for row_id, subject_id in self.row_to_subject.items():
            self.subject_rows[subject_id].append(row_id)
        for subject_id in self.subject_rows:
            self.subject_rows[subject_id].sort(
                key=lambda rid: (int((self.row_by_id.get(rid) or {}).get("source_row_number") or 10**9), rid)
            )
        self._first_row_for_subject: dict[str, str] = {}
        for subject_id, row_ids in self.subject_rows.items():
            if row_ids:
                self._first_row_for_subject[subject_id] = row_ids[0]

    # -- evidence ------------------------------------------------------------

    def _normalise_evidence(self) -> None:
        cleaned: list[dict[str, Any]] = []
        for item in self.evidence:
            record = dict(item)
            subject_id = _ev_subject(record)
            if subject_id:
                record["subject_id"] = subject_id
                if not _text(record.get("entity_id")):
                    record["entity_id"] = subject_id
            if not _text(record.get("evidence_id")):
                self.warnings.append("发现缺少 evidence_id 的证据记录，仍保留原文但不计入可回溯结论。")
            cleaned.append(record)
        self.evidence = cleaned
        self.evidence_by_subject: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.evidence_by_product: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for record in self.evidence:
            subject_id = _ev_subject(record)
            if subject_id:
                self.evidence_by_subject[subject_id].append(record)
            product_id = _text(record.get("product_id"))
            if product_id:
                self.evidence_by_product[product_id].append(record)

    def _normalise_coverage(self) -> None:
        self.coverage_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for item in self.coverage:
            subject_id = _text(item.get("subject_id"))
            product_id = _text(item.get("product_id"))
            if subject_id and product_id:
                self.coverage_by_key[(subject_id, product_id)] = dict(item)

    # -- shared lookups ------------------------------------------------------

    def subject_name(self, subject_id: Any) -> str:
        subject_id = _text(subject_id)
        profile = self.profile_by_id.get(subject_id) or self.subjects.get(subject_id) or {}
        return _text(profile.get("enterprise_name")) or subject_id

    def evidence_for(self, subject_id: str, product_ids: Sequence[str] | None = None) -> list[dict[str, Any]]:
        rows = self.evidence_by_subject.get(subject_id, [])
        if product_ids is None:
            return rows
        wanted = set(product_ids)
        return [row for row in rows if _text(row.get("product_id")) in wanted]

    def coverage_for(self, subject_id: str, product_id: str) -> dict[str, Any] | None:
        return self.coverage_by_key.get((subject_id, product_id))

    def conclusive(self, subject_id: str, product_id: str) -> bool:
        coverage = self.coverage_for(subject_id, product_id)
        if coverage:
            state = _text(coverage.get("state"))
            if state in {"covered", "empty"} and coverage.get("denominator_eligible") is True:
                return True
        return any(
            _ev_status(row) in {"observed", "zero"}
            for row in self.evidence_for(subject_id, [product_id])
        )

    def has_positive(self, subject_id: str, product_id: str) -> bool:
        for row in self.evidence_for(subject_id, [product_id]):
            if _is_positive_hit(row):
                return True
        coverage = self.coverage_for(subject_id, product_id)
        if coverage and _text(coverage.get("state")) == "covered" and int(coverage.get("record_count") or 0) > 0:
            # Coverage can say a record exists while all projected fields were
            # not disclosed.  The record itself is a positive presence fact.
            return True
        return False

    def topic_products(self, topic: str) -> list[str]:
        return list(PRODUCTS_BY_TOPIC.get(topic, []))

    def subjects_with_topic_hit(self, topic: str) -> list[str]:
        products = self.topic_products(topic)
        result = []
        for subject_id in self.confirmed_ids:
            if any(self.has_positive(subject_id, product_id) for product_id in products):
                result.append(subject_id)
        return result


def _apply_overview_age_fields(ctx: _Context) -> None:
    """Derive ages only from canonical complete founding dates.

    Year-only and month-only founding dates remain useful as ``found_year``
    but cannot justify a precise age band.  Future dates and invalid values
    stay unknown instead of becoming zero.
    """
    cutoff = ctx.as_of_date.isoformat()
    for profile in ctx.profile_by_id.values():
        found_time = _text(profile.get("found_time"))
        found_year = _founding_year(found_time)
        if found_year is not None and found_time > cutoff[:len(found_time)]:
            found_year = None
        profile["found_year"] = found_year
        found_date = _full_calendar_date(found_time)
        age = _calendar_age(ctx.as_of_date, found_date) if found_date else None
        profile["age_years"] = age
        profile["age_band"] = _age_band(age)


# ---------------------------------------------------------------------------
# Profiles and roster mapping
# ---------------------------------------------------------------------------


def _subject_evidence(ctx: _Context, subject_id: str, product_names: Sequence[str] = ()) -> list[dict[str, Any]]:
    rows = ctx.evidence_by_subject.get(subject_id, [])
    if not product_names:
        return rows
    order = {name: index for index, name in enumerate(product_names)}
    return sorted(
        rows,
        key=lambda row: order.get(PRODUCT_NAME_BY_ID.get(_text(row.get("product_id")), ""), len(order)),
    )


def _first_value(
    evidence: Sequence[Mapping[str, Any]],
    fields: Sequence[str],
    *,
    statuses: Sequence[str] = ("observed", "zero"),
) -> Any:
    for field in fields:
        for record in evidence:
            if _field_matches(_text(record.get("source_field")), field) and _ev_status(record) in statuses:
                raw = _ev_raw(record)
                if not _is_missing(raw):
                    return raw
    return None


def _all_labels(evidence: Sequence[Mapping[str, Any]], fields: Sequence[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for record in evidence:
        if not _field_matches(_text(record.get("source_field")), fields[0]) and not any(
            _field_matches(_text(record.get("source_field")), field) for field in fields
        ):
            continue
        if _ev_status(record) not in {"observed", "zero", "truncated"}:
            continue
        labels, _complete = _labels_from_record(record)
        for label in labels:
            if label not in seen:
                seen.add(label)
                result.append(label)
    return result


def _first_record(
    evidence: Sequence[Mapping[str, Any]], fields: Sequence[str], *, statuses: Sequence[str] = ("observed", "zero")
) -> Mapping[str, Any] | None:
    for field in fields:
        for record in evidence:
            if _field_matches(_text(record.get("source_field")), field) and _ev_status(record) in statuses:
                return record
    return None


def _profile_text_for_match(ctx: _Context, subject_id: str) -> str:
    if subject_id in ctx._subject_text_cache:
        return ctx._subject_text_cache[subject_id]
    profile = ctx.profile_by_id.get(subject_id, {})
    pieces: list[str] = []
    pieces.extend(_text(item) for item in profile.get("keywords") or [])
    pieces.append(_text(profile.get("industry")))
    pieces.append(_text(profile.get("industry_l1")))
    pieces.append(_text(profile.get("industry_l2")))
    pieces.append(_text(profile.get("industry_l3")))
    evidence = ctx.evidence_by_subject.get(subject_id, [])
    for field in (
        "businessTags",
        "tagNames",
        "desc",
        "business",
        "businessScopeList",
        "description",
        "productList",
        "mainDeviceList",
        "companyTechnicList",
        "brandName",
        "productCategoriesStatInfo",
    ):
        for record in evidence:
            if _field_matches(_text(record.get("source_field")), field) and _ev_status(record) in {
                "observed",
                "zero",
                "truncated",
            }:
                labels, _complete = _labels_from_record(record, limit=30)
                pieces.extend(labels)
    text = _norm(" ".join(piece for piece in pieces if piece))
    ctx._subject_text_cache[subject_id] = text
    return text


def _build_profiles(ctx: _Context) -> None:
    base_order = ("工商照面", "企业标签", "企业指标", "企业行业（国标）", "企业产品标签", "企业简介")
    for subject_id in ctx.confirmed_ids:
        subject = ctx.subjects.get(subject_id) or {}
        evidence = _subject_evidence(ctx, subject_id, base_order)
        industry_l1 = _text(_first_value(evidence, ["industry.firstIndustry", "firstIndustry"]))
        industry_l2 = _text(_first_value(evidence, ["industry.secondIndustry", "secondIndustry"]))
        industry_l3 = _text(_first_value(evidence, ["industry.thirdIndustry", "thirdIndustry"]))
        industry_l4 = _text(_first_value(evidence, ["industry.fourthIndustry", "fourthIndustry"]))
        industry = industry_l2 or industry_l1 or industry_l3 or ""
        if not industry:
            industry_label = _first_value(evidence, ["industry.originCode"])
            industry = _text(industry_label)
        size = _text(_first_value(evidence, ["enterpriseSize"]))
        size_source = "企业指标.enterpriseSize" if size else ""
        if not size:
            size = _text(_first_value(evidence, ["calEnterpriseScale"]))
            size_source = "工商照面.calEnterpriseScale" if size else ""
        if not size:
            size = _text(_first_value(evidence, ["enterpriseScaleAlgValue"]))
            size_source = "企业标签.enterpriseScaleAlgValue" if size else ""
        headcount_raw = ""
        headcount_source = ""
        if ctx.stage == OVERVIEW_STAGE:
            # The headcount side is independent of the explicit size tier.
            # Prefer the first parseable field and keep its original text for
            # the overview normaliser; never convert an interval into a tier.
            for field in ("calEnterpriseScale", "enterpriseScaleAlgValue", "enterpriseSize"):
                raw = _text(_first_value(evidence, [field]))
                if raw and headcount_band(raw):
                    headcount_raw = raw
                    headcount_source = field
                    break
        province = _text(_first_value(evidence, ["addressValue.province"]))
        city = _text(_first_value(evidence, ["addressValue.city"]))
        district = _text(_first_value(evidence, ["addressValue.district"]))
        address = _text(_first_value(evidence, ["addressValue.value"])) or "".join(
            part for part in (province, city, district) if part
        )

        tags: list[str] = []
        tag_sources: list[str] = []
        keywords_truncated = any(
            _ev_status(record) == "truncated"
            and any(
                _field_matches(_text(record.get("source_field")), field)
                for field in ("businessTags", "tagNames", "productCategoriesStatInfo")
            )
            for record in evidence
        )
        for field, label in (
            ("businessTags", "企业标签"),
            ("tagNames", "产品标签"),
            ("productCategoriesStatInfo", "产品类目"),
        ):
            values = _all_labels(evidence, [field])
            if values:
                tag_sources.append(f"{label}:{field}")
            for value in values:
                if value not in tags and value not in GENERIC_TERMS:
                    tags.append(value)
        # Industry names are kept in the separate industry fields.  The
        # keyword dimension is for observed business/product labels, so a
        # missing tag list cannot look like a complete theme census.
        keywords: list[str] = []
        for item in tags:
            if item and item not in keywords:
                keywords.append(item)
        keywords = keywords[:20]

        enterprise_classification = _text(
            _first_value(evidence, ["enterpriseClassification"])
        )
        if not enterprise_classification:
            classification = _first_value(evidence, ["enterpriseClassification"])
            if isinstance(classification, Mapping):
                enterprise_classification = _text(
                    classification.get("value") or classification.get("name") or classification.get("label")
                )

        flags: dict[str, Any] = {}
        for field, key in (
            ("isHighTechEnterprise", "is_high_tech"),
            ("isSpecializedAndNew", "is_specialized_and_new"),
            ("isSpecializedAndNewGiant", "is_specialized_and_new_giant"),
            ("hasStock", "has_stock"),
            ("isUnicornEnterprise", "is_unicorn"),
            ("isGazelleEnterprise", "is_gazelle"),
            ("isAboveScaleIndustry", "is_above_scale_industry"),
            ("isAboveScaleWholesaleRetail", "is_above_scale_wholesale_retail"),
            ("isAboveScaleAccommodationCatering", "is_above_scale_accommodation_catering"),
            ("isAboveScaleService", "is_above_scale_service"),
            ("isMicroEnterprise", "is_micro"),
        ):
            raw = _first_value(evidence, [field])
            flag = _yes_no(raw)
            if flag is not None:
                flags[key] = flag

        found_time = _text(_first_value(evidence, ["foundTime"]))
        found_date = _parse_date(found_time)
        age_years = None
        if found_date and found_date <= ctx.as_of_date:
            age_years = int((ctx.as_of_date - found_date).days // 365.25)

        reg_capital_record = _first_record(evidence, ["regCapital.value"])
        reg_capital = None
        reg_capital_unit = ""
        if reg_capital_record is not None:
            number = _ev_number(reg_capital_record)
            if number:
                reg_capital, reg_capital_unit = _num_out(number[0]), number[1] or _text(
                    _first_value(evidence, ["regCapital.coinType"])
                )

        profile: dict[str, Any] = {
            "subject_id": subject_id,
            "enterprise_name": _text(subject.get("enterprise_name")),
            "social_credit_code": _text(subject.get("social_credit_code")),
            "industry": industry,
            "industry_l1": industry_l1,
            "industry_l2": industry_l2,
            "industry_l3": industry_l3,
            "industry_l4": industry_l4,
            "industry_code": _text(_first_value(evidence, ["industry.originCode"])),
            "size": size,
            "size_source": size_source,
            "province": province,
            "city": city,
            "district": district,
            "registered_address": address,
            "keywords": keywords,
            "keyword_sources": tag_sources,
            "keywords_complete": not keywords_truncated,
            "keywords_truncated": keywords_truncated,
            "keyword_note": (
                "部分标签/产品词表被上游截断；只保留可单独解析的完整列表项，不把截断 JSON 当一个词，"
                "也不据此声称词表完整或“无标签”。"
                if keywords_truncated
                else ""
            ),
            "group_id": "",
            "group_ids": [],
            "user_group": "",
            "rule_group": "",
            "user_groups": [],
            "rule_groups": [],
            "source_row_ids": list(subject.get("source_row_ids") or ctx.subject_rows.get(subject_id, [])),
            "resolution_status": _text(subject.get("resolution_status")) or "confirmed",
            "duplicate_row_count": int(subject.get("duplicate_row_count") or 0),
            "evidence_ids": [item for item in (_ev_id(row) for row in ctx.evidence_by_subject.get(subject_id, [])) if item],
            "evidence_count": len(ctx.evidence_by_subject.get(subject_id, [])),
            "as_of": ctx.as_of,
            "found_time": found_time,
            "found_year": found_date.year if found_date else None,
            "age_years": age_years,
            "enterprise_type": _text(_first_value(evidence, ["enterpriseType"])),
            "oper_status": _text(_first_value(evidence, ["operStatus"])),
            "enterprise_classification": enterprise_classification,
            "registered_capital": reg_capital,
            "registered_capital_unit": reg_capital_unit,
            "tags": tags[:30],
            "flags": flags,
            "is_high_tech": flags.get("is_high_tech"),
            "is_specialized_and_new": flags.get("is_specialized_and_new"),
            "has_stock": flags.get("has_stock"),
            "business_scope": _compact(_first_value(evidence, ["business"]), 300),
            "description": _compact(_first_value(evidence, ["desc"]), 300),
        }
        for flag_key, flag_value in flags.items():
            profile[flag_key] = flag_value
        if ctx.stage == OVERVIEW_STAGE:
            profile["headcount_band"] = headcount_raw
            profile["headcount_source"] = headcount_source
        profile["evidence_ids"], profile["evidence_ids_truncated"] = _cap_ids(profile["evidence_ids"], 100)
        ctx.profile_by_id[subject_id] = profile


def _identity_outcome(
    ctx: _Context, row: dict[str, Any], subject_frequency: Counter[str]
) -> tuple[str, str, str, bool, str]:
    """Return (outcome, mapping_status, match_basis, counted_in_N, reason)."""
    row_id = row["row_id"]
    identity = ctx.identity_by_row.get(row_id)
    if identity is None:
        if ctx.mode == "dry-run":
            return "not_queried", "not_queried", "not_attempted", False, "试运行未查询主体视图"
        return "not_queried", "not_queried", "not_attempted", False, "当前快照无该行的身份记录"
    mapping_status = _text(identity.get("mapping_status"))
    subject_id = _text(identity.get("subject_id"))
    candidate_count = int(identity.get("candidate_count") or 0)
    if mapping_status == "matched" and subject_id in ctx.confirmed_set:
        projected = ctx.row_to_subject.get(row_id)
        if projected:
            duplicate = subject_frequency.get(subject_id, 0) > 1 and ctx._first_row_for_subject.get(subject_id) != row_id
            return (
                "duplicate_row" if duplicate else "matched",
                "duplicate" if duplicate else "matched",
                _match_basis(ctx, row, subject_id),
                not duplicate,
                "同一主体的重复名单行" if duplicate else "",
            )
        return "unmatched", "matched", "subject_missing", False, "身份记录指向的主体不在当前快照"
    if mapping_status == "ambiguous":
        return "ambiguous", "ambiguous", "candidate_pending", False, f"{candidate_count} 个候选待人工选择"
    if mapping_status == "unmatched":
        return "unmatched", "unmatched", "not_matched", False, "未匹配到可核实主体"
    if mapping_status == "excluded":
        return "excluded", "excluded", "excluded", False, "用户或流程已排除该行"
    if mapping_status == "duplicate":
        return "duplicate_row", "duplicate", "duplicate", False, "服务端标记为重复行"
    return "not_queried", mapping_status or "not_queried", "unknown", False, "当前快照未给出可确认映射"


def _match_basis(ctx: _Context, row: Mapping[str, Any], subject_id: str) -> str:
    subject = ctx.subjects.get(subject_id) or {}
    code = _text(row.get("social_credit_code"))
    name = _text(row.get("enterprise_name"))
    if code and code == _text(subject.get("social_credit_code")):
        return "social_credit_code"
    if name and _norm(name) == _norm(subject.get("enterprise_name")):
        return "exact_name"
    candidate = next(
        (
            item
            for item in ctx.candidates
            if _text(item.get("row_id")) == _text(row.get("row_id"))
            and (
                (code and _text(item.get("social_credit_code")) == code)
                or (name and _norm(item.get("enterprise_name")) == _norm(name))
            )
        ),
        None,
    )
    if candidate:
        return _text(candidate.get("match_reason")) or "candidate"
    return "subject_record"


def _build_mappings(ctx: _Context) -> None:
    subject_frequency = Counter(ctx.row_to_subject.values())
    for row in ctx.row_order:
        row_id = row["row_id"]
        identity = ctx.identity_by_row.get(row_id) or {}
        subject_id = ctx.row_to_subject.get(row_id, "")
        outcome, mapping_status, match_basis, counted, reason = _identity_outcome(ctx, row, subject_frequency)
        candidate_ids = [
            _text(item.get("candidate_id"))
            for item in ctx.candidates
            if _text(item.get("row_id")) == row_id and _text(item.get("candidate_id"))
        ]
        base_evidence = []
        if subject_id:
            base_evidence = [
                item
                for item in ctx.evidence_by_subject.get(subject_id, [])
                if _text(item.get("topic")) in BASE_TOPICS
            ]
        evidence_ids, truncated = _cap_ids((_ev_id(item) for item in base_evidence), 20)
        duplicate_of = ""
        if outcome == "duplicate_row" and subject_id:
            duplicate_of = subject_id
        ctx.mappings.append(
            {
                "row_id": row_id,
                "source_row_number": row.get("source_row_number"),
                "enterprise_name": _text(row.get("enterprise_name") or identity.get("enterprise_name")),
                "social_credit_code": _text(row.get("social_credit_code") or identity.get("social_credit_code")),
                "outcome": outcome,
                "mapping_status": mapping_status,
                "subject_id": subject_id,
                "match_basis": match_basis,
                "reason": reason,
                "candidate_ids": candidate_ids,
                "evidence_ids": evidence_ids,
                "evidence_count": len(base_evidence),
                "evidence_ids_truncated": truncated,
                "duplicate_of_subject": duplicate_of,
                "counted_in_N": bool(counted and subject_id in ctx.confirmed_set),
            }
        )

    # Candidates are preserved as references, not as confirmed subjects.
    subject_by_code = {
        _text(subject.get("social_credit_code")): subject_id
        for subject_id, subject in ctx.subjects.items()
        if _text(subject.get("social_credit_code"))
    }
    subject_by_name = {
        _norm(subject.get("enterprise_name")): subject_id
        for subject_id, subject in ctx.subjects.items()
        if _text(subject.get("enterprise_name"))
    }
    for item in ctx.candidates:
        row_id = _text(item.get("row_id"))
        candidate_name = _text(item.get("enterprise_name") or item.get("candidate_name"))
        credit_code = _text(item.get("social_credit_code") or item.get("credit_code"))
        subject_id = subject_by_code.get(credit_code) or subject_by_name.get(_norm(candidate_name))
        row_outcome = next((mapping["outcome"] for mapping in ctx.mappings if mapping["row_id"] == row_id), "")
        if row_outcome == "excluded":
            status = "rejected_unknown"
        elif subject_id and ctx.row_to_subject.get(row_id) == subject_id:
            status = "selected"
        else:
            status = "unresolved"
        ctx.candidate_rows.append(
            {
                "candidate_id": _text(item.get("candidate_id")),
                "candidate_name": candidate_name,
                "enterprise_name": candidate_name,
                "row_id": row_id,
                "name_id": _text(item.get("name_id")),
                "credit_code": credit_code,
                "social_credit_code": credit_code,
                "match_basis": _text(item.get("match_reason")),
                "match_reason": _text(item.get("match_reason")),
                "status": status,
                "evidence_ids": [],
            }
        )

    # Authorised local labels are retained for the modelling layer only, and
    # never for a direct basic/overview build.
    if ctx.stage != OVERVIEW_STAGE:
        for row in ctx.rows:
            local = row.get("local")
            if isinstance(local, Mapping) and local:
                subject_id = ctx.row_to_subject.get(row["row_id"], "")
                ctx.local_labels.append(
                    {
                        "row_id": row["row_id"],
                        "subject_id": subject_id,
                        "labels": dict(local),
                    }
                )


# ---------------------------------------------------------------------------
# Cohort construction
# ---------------------------------------------------------------------------


def _business_terms(ctx: _Context) -> list[str]:
    raw = " ".join(part for part in (ctx.business, ctx.goal) if part)
    norm = _norm(raw)
    terms: list[str] = []
    seen: set[str] = set()

    def add(term: str) -> None:
        cleaned = term.strip()
        if not cleaned or cleaned in GENERIC_TERMS or _norm(cleaned) in {_norm(item) for item in terms}:
            return
        if len(_norm(cleaned)) < 2:
            return
        seen.add(_norm(cleaned))
        terms.append(cleaned)

    for term in BUSINESS_LEXICON:
        if _norm(term) and _norm(term) in norm:
            add(term)
    for subject_id in ctx.confirmed_ids:
        profile = ctx.profile_by_id.get(subject_id, {})
        for keyword in profile.get("keywords") or []:
            if len(_norm(keyword)) >= 2 and _norm(keyword) in norm:
                add(keyword)
    # Keep chunks only when the user wrote a short, specific phrase.
    for chunk in re.split(r"[\s,，;；、/|（）()]+", raw):
        cleaned = chunk.strip()
        if 2 <= len(_norm(cleaned)) <= 12 and cleaned not in GENERIC_TERMS:
            add(cleaned)
    terms.sort(key=lambda term: (-len(_norm(term)), term))
    return terms[:8]


def _subject_matches_term(ctx: _Context, subject_id: str, term: str) -> bool:
    norm_term = _norm(term)
    if len(norm_term) < 2:
        return False
    text = _profile_text_for_match(ctx, subject_id)
    if norm_term in text:
        return True
    profile = ctx.profile_by_id.get(subject_id, {})
    for keyword in profile.get("keywords") or []:
        norm_keyword = _norm(keyword)
        if norm_keyword and norm_keyword != norm_term and (
            norm_term in norm_keyword or norm_keyword in norm_term
        ) and min(len(norm_term), len(norm_keyword)) >= 2:
            return True
    return False


def _keyword_evidence(ctx: _Context, subject_id: str, term: str) -> list[str]:
    norm_term = _norm(term)
    ids: list[str] = []
    for record in ctx.evidence_by_subject.get(subject_id, []):
        if _is_name_field(_text(record.get("source_field"))):
            continue
        if _ev_status(record) not in {"observed", "zero", "truncated"}:
            continue
        # For truncated lists only closed JSON items are observed.  The
        # unfinished tail and JSON punctuation are never matched as keywords.
        text = _ev_text(record)
        if not text:
            continue
        if norm_term in _norm(text):
            evidence_id = _ev_id(record)
            if evidence_id:
                ids.append(evidence_id)
    return ids


def _topic_evidence_ids(ctx: _Context, subject_id: str, topic: str) -> list[str]:
    products = set(ctx.topic_products(topic))
    return [
        _ev_id(record)
        for record in ctx.evidence_by_subject.get(subject_id, [])
        if _text(record.get("product_id")) in products and _ev_id(record)
    ]


def _add_auto_candidate(
    ctx: _Context,
    *,
    key: str,
    title: str,
    rule: str,
    member_ids: Iterable[str],
    priority: int,
    evidence_for_member: Mapping[str, Sequence[str]] | None = None,
    dimension: str = "",
    value: str = "",
    caveat: str = "",
) -> None:
    members = sorted({subject_id for subject_id in member_ids if subject_id in ctx.confirmed_set})
    if len(members) < 2:
        return
    if len(members) >= len(ctx.confirmed_ids) and len(ctx.confirmed_ids) > 2:
        return
    evidence_for_member = evidence_for_member or {}
    ctx.auto_candidates.append(
        {
            "cohort_key": key[:80],
            "title": title,
            "source": "rule",
            "rule": rule,
            "member_ids": members,
            "priority": priority,
            "evidence_for_member": {sid: list(evidence_for_member.get(sid, [])) for sid in members},
            "dimension": dimension,
            "value": value,
            "caveat": caveat,
        }
    )


def _build_auto_candidates(ctx: _Context) -> None:
    # 1) Terms explicitly present in the user's business description and in
    # observed labels.  Company names are deliberately not searched.
    for term in _business_terms(ctx):
        members = [sid for sid in ctx.confirmed_ids if _subject_matches_term(ctx, sid, term)]
        evidence = {sid: _keyword_evidence(ctx, sid, term) for sid in members}
        _add_auto_candidate(
            ctx,
            key=_auto_key("kw", term),
            title=f"业务主题：{term}",
            rule=f"企业标签/产品标签/主营描述中出现与本次业务相同的主题词“{term}”；不包含企业名称匹配",
            member_ids=members,
            priority=10 + min(len(_norm(term)), 12),
            evidence_for_member=evidence,
            dimension="keywords",
            value=term,
            caveat=(
                "主题词共现不等于采购意向，也不证明该企业使用或需要本次产品"
                + (
                    "；部分企业的标签词表被截断，只能作为已观察候选，不能据此判断无相关标签"
                    if any(profile.get("keywords_truncated") for profile in ctx.profile_by_id.values())
                    else ""
                )
            ),
        )

    # 2) Shared cross-industry themes from observed labels.
    keyword_subjects: dict[str, set[str]] = defaultdict(set)
    for subject_id, profile in ctx.profile_by_id.items():
        for keyword in profile.get("keywords") or []:
            if keyword and keyword not in GENERIC_TERMS and 2 <= len(_norm(keyword)) <= 30:
                keyword_subjects[keyword].add(subject_id)
    business_keys = {_norm(term) for term in _business_terms(ctx)}
    cross_candidates: list[tuple[int, str, list[str], int]] = []
    for keyword, subjects in keyword_subjects.items():
        if len(subjects) < 3 or _norm(keyword) in business_keys:
            continue
        industries = {
            _text((ctx.profile_by_id.get(sid) or {}).get("industry_l1"))
            for sid in subjects
            if _text((ctx.profile_by_id.get(sid) or {}).get("industry_l1"))
        }
        if len(industries) < 2:
            continue
        cross_candidates.append((len(subjects) + len(industries) * 2, keyword, sorted(subjects), len(industries)))
    cross_candidates.sort(reverse=True)
    for _score, keyword, members, industry_count in cross_candidates[:3]:
        evidence = {sid: _keyword_evidence(ctx, sid, keyword) for sid in members}
        _add_auto_candidate(
            ctx,
            key=_auto_key("cross", keyword),
            title=f"跨行业共同主题：{keyword}",
            rule=f"标签“{keyword}”出现在 {len(members)} 家主体、覆盖 {industry_count} 个行业门类；只描述资料共现",
            member_ids=members,
            priority=25,
            evidence_for_member=evidence,
            dimension="keywords",
            value=keyword,
            caveat="跨行业共现可作为同一案例交流的线索，不表示这些企业有相同采购需求",
        )

    # 3) Observed role labels, kept distinct from the user's own customer role.
    role_map: dict[str, list[str]] = defaultdict(list)
    for subject_id, profile in ctx.profile_by_id.items():
        value = _text(profile.get("enterprise_classification"))
        if value:
            role_map[value].append(subject_id)
    for value, members in sorted(role_map.items(), key=lambda pair: (-len(pair[1]), pair[0]))[:2]:
        evidence = {
            sid: [
                _ev_id(record)
                for record in ctx.evidence_by_subject.get(sid, [])
                if _field_matches(_text(record.get("source_field")), "enterpriseClassification") and _ev_id(record)
            ]
            for sid in members
        }
        _add_auto_candidate(
            ctx,
            key=_auto_key("role", value),
            title=f"标签角色：{value}",
            rule=f"企业标签.enterpriseClassification = “{value}”（旷湖标签口径）",
            member_ids=members,
            priority=32,
            evidence_for_member=evidence,
            dimension="enterprise_classification",
            value=value,
            caveat="旷湖“生产型/销售型”与用户的“终端客户/经销商”不是同一口径，不能直接改写成客户角色",
        )

    # 4) Confirmed topic evidence: a cohort only when at least two subjects
    # actually have a positive/observed record for that topic.
    selected_topics = { _text(item.get("topic")) for item in ctx.selections if _text(item.get("topic")) }
    for topic in DEEP_TOPICS:
        members = ctx.subjects_with_topic_hit(topic)
        if len(members) < 2:
            continue
        evidence = {sid: _topic_evidence_ids(ctx, sid, topic) for sid in members}
        _add_auto_candidate(
            ctx,
            key=_auto_key("topic", topic),
            title=f"有{TOPIC_LABELS.get(topic, topic)}资料",
            rule=f"专题 {topic} 中至少一条已观测记录（或覆盖记录显示有记录）；缺失记录不等于没有该事实",
            member_ids=members,
            priority=18 if topic in selected_topics else 55,
            evidence_for_member=evidence,
            dimension="topic",
            value=topic,
            caveat="仅表示公开来源有已取得记录，不代表完整经营事实或实时需求",
        )

    # 5) Structural fallbacks.  These are useful only when they have enough
    # members; they never replace the user's own groups.
    industry_l1: dict[str, list[str]] = defaultdict(list)
    industry_l2: dict[str, list[str]] = defaultdict(list)
    size_map: dict[str, list[str]] = defaultdict(list)
    province_map: dict[str, list[str]] = defaultdict(list)
    high_tech: list[str] = []
    for subject_id, profile in ctx.profile_by_id.items():
        if _text(profile.get("industry_l1")):
            industry_l1[_text(profile.get("industry_l1"))].append(subject_id)
        if _text(profile.get("industry_l2")):
            industry_l2[_text(profile.get("industry_l2"))].append(subject_id)
        if _text(profile.get("size")):
            size_map[_text(profile.get("size"))].append(subject_id)
        if _text(profile.get("province")):
            province_map[_text(profile.get("province"))].append(subject_id)
        if profile.get("is_high_tech") is True:
            high_tech.append(subject_id)
    for value, members in sorted(industry_l1.items(), key=lambda pair: (-len(pair[1]), pair[0]))[:2]:
        evidence = {
            sid: [
                _ev_id(record)
                for record in ctx.evidence_by_subject.get(sid, [])
                if _field_matches(_text(record.get("source_field")), "industry.firstIndustry") and _ev_id(record)
            ]
            for sid in members
        }
        _add_auto_candidate(
            ctx,
            key=_auto_key("industry", value),
            title=f"行业门类：{value}",
            rule=f"工商照面.industry.firstIndustry = “{value}”",
            member_ids=members,
            priority=62,
            evidence_for_member=evidence,
            dimension="industry_l1",
            value=value,
            caveat="国标行业是登记口径，不能替代实际业务结构",
        )
    for value, members in sorted(industry_l2.items(), key=lambda pair: (-len(pair[1]), pair[0]))[:2]:
        evidence = {
            sid: [
                _ev_id(record)
                for record in ctx.evidence_by_subject.get(sid, [])
                if _field_matches(_text(record.get("source_field")), "industry.secondIndustry") and _ev_id(record)
            ]
            for sid in members
        }
        _add_auto_candidate(
            ctx,
            key=_auto_key("industry2", value),
            title=f"行业大类：{value}",
            rule=f"工商照面.industry.secondIndustry = “{value}”",
            member_ids=members,
            priority=64,
            evidence_for_member=evidence,
            dimension="industry_l2",
            value=value,
            caveat="国标行业是登记口径，不能替代实际业务结构",
        )
    for value, members in sorted(size_map.items(), key=lambda pair: (-len(pair[1]), pair[0]))[:2]:
        if len(members) < 3:
            continue
        evidence = {
            sid: [
                _ev_id(record)
                for record in ctx.evidence_by_subject.get(sid, [])
                if _field_matches(_text(record.get("source_field")), "enterpriseSize") and _ev_id(record)
            ]
            for sid in members
        }
        _add_auto_candidate(
            ctx,
            key=_auto_key("size", value),
            title=f"{value}企业",
            rule=f"企业指标.enterpriseSize = “{value}”",
            member_ids=members,
            priority=70,
            evidence_for_member=evidence,
            dimension="size",
            value=value,
            caveat="企业规模为当前快照口径，不能还原历史规模",
        )
    mentions_region = any(
        word in (ctx.business + ctx.goal)
        for word in ("区域", "地域", "城市", "本地", "华东", "华南", "华北", "西部", "沿海", "布局")
    )
    if mentions_region or len(ctx.confirmed_ids) >= 10:
        for value, members in sorted(province_map.items(), key=lambda pair: (-len(pair[1]), pair[0]))[:1]:
            if len(members) < 3:
                continue
            evidence = {
                sid: [
                    _ev_id(record)
                    for record in ctx.evidence_by_subject.get(sid, [])
                    if _field_matches(_text(record.get("source_field")), "addressValue.province") and _ev_id(record)
                ]
                for sid in members
            }
            _add_auto_candidate(
                ctx,
                key=_auto_key("region", value),
                title=f"{value}企业",
                rule=f"工商照面.addressValue.province = “{value}”",
                member_ids=members,
                priority=80,
                evidence_for_member=evidence,
                dimension="province",
                value=value,
                caveat="注册地不等于办公地、销售地或项目地",
            )
    if len(high_tech) >= 2:
        evidence = {
            sid: [
                _ev_id(record)
                for record in ctx.evidence_by_subject.get(sid, [])
                if _field_matches(_text(record.get("source_field")), "isHighTechEnterprise") and _ev_id(record)
            ]
            for sid in high_tech
        }
        _add_auto_candidate(
            ctx,
            key=_auto_key("flag", "高新技术企业"),
            title="高新技术企业",
            rule="企业标签.isHighTechEnterprise = 是",
            member_ids=high_tech,
            priority=42,
            evidence_for_member=evidence,
            dimension="flags",
            value="高新技术企业",
            caveat="资质标签不代表当前研发投入、收入或采购意向",
        )


def _dedupe_auto_candidates(candidates: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    chosen: list[dict[str, Any]] = []
    for candidate in sorted(candidates, key=lambda item: (int(item.get("priority") or 99), -len(item.get("member_ids") or []), item.get("cohort_key") or "")):
        members = set(candidate.get("member_ids") or [])
        if not members:
            continue
        duplicate = False
        for existing in chosen:
            existing_members = set(existing.get("member_ids") or [])
            if not existing_members:
                continue
            overlap = len(members & existing_members)
            union = len(members | existing_members)
            if union and overlap / union >= 0.9:
                duplicate = True
                break
        if not duplicate:
            chosen.append(candidate)
        if len(chosen) >= 10:
            break
    return chosen


def _topic_hit_stats(ctx: _Context, topic: str, subject_ids: Sequence[str]) -> tuple[int, int]:
    """Return (K, H) for a topic within a subject scope."""
    products = ctx.topic_products(topic)
    k = 0
    h = 0
    for subject_id in subject_ids:
        conclusive = any(ctx.conclusive(subject_id, product_id) for product_id in products)
        if conclusive:
            k += 1
        if any(ctx.has_positive(subject_id, product_id) for product_id in products):
            h += 1
    return k, h


def _difference_rows(ctx: _Context, cohort: Mapping[str, Any], members: Sequence[str]) -> list[str]:
    member_set = set(members)
    rest = [sid for sid in ctx.confirmed_ids if sid not in member_set]
    if not rest:
        return []
    dimensions: list[tuple[str, dict[str, str], str]] = [
        ("industry_l2", {sid: _text((ctx.profile_by_id.get(sid) or {}).get("industry_l2")) for sid in ctx.confirmed_ids}, "二级行业"),
        ("industry_l1", {sid: _text((ctx.profile_by_id.get(sid) or {}).get("industry_l1")) for sid in ctx.confirmed_ids}, "行业门类"),
        ("size", {sid: _text((ctx.profile_by_id.get(sid) or {}).get("size")) for sid in ctx.confirmed_ids}, "企业规模"),
        ("province", {sid: _text((ctx.profile_by_id.get(sid) or {}).get("province")) for sid in ctx.confirmed_ids}, "注册省份"),
        ("enterprise_classification", {sid: _text((ctx.profile_by_id.get(sid) or {}).get("enterprise_classification")) for sid in ctx.confirmed_ids}, "标签角色"),
    ]
    scored: list[tuple[float, str]] = []
    for dimension, values, label in dimensions:
        in_known = [sid for sid in members if values.get(sid)]
        out_known = [sid for sid in rest if values.get(sid)]
        if len(in_known) < 2 or not out_known:
            continue
        counts_in = Counter(values[sid] for sid in in_known)
        counts_out = Counter(values[sid] for sid in out_known)
        for value, in_h in counts_in.items():
            out_h = counts_out.get(value, 0)
            in_rate = in_h / len(in_known)
            out_rate = out_h / len(out_known) if out_known else 0.0
            difference = in_rate - out_rate
            if in_h < 2 or difference < 0.15 or in_rate < 0.4:
                continue
            score = difference * (1 + math.log1p(in_h))
            scored.append(
                (
                    score,
                    f"{label}：{value} 本群 {in_h}/{len(in_known)}（{in_rate * 100:.1f}%），其余 {out_h}/{len(out_known)}（{out_rate * 100:.1f}%）",
                )
            )
    # Multi-label keywords: explicit set comparison, not a synthetic ranking.
    keyword_members: dict[str, set[str]] = defaultdict(set)
    for subject_id, profile in ctx.profile_by_id.items():
        for keyword in profile.get("keywords") or []:
            keyword_members[keyword].add(subject_id)
    in_keyword_known = [sid for sid in members if (ctx.profile_by_id.get(sid) or {}).get("keywords")]
    out_keyword_known = [sid for sid in rest if (ctx.profile_by_id.get(sid) or {}).get("keywords")]
    if len(in_keyword_known) >= 2 and out_keyword_known:
        for keyword, holders in keyword_members.items():
            in_h = len(holders & member_set)
            out_h = len(holders & set(rest))
            in_rate = in_h / len(in_keyword_known)
            out_rate = out_h / len(out_keyword_known)
            difference = in_rate - out_rate
            if in_h < 2 or difference < 0.15 or in_rate < 0.4:
                continue
            scored.append(
                (
                    difference * (1 + math.log1p(in_h)),
                    f"业务关键词“{keyword}” 本群 {in_h}/{len(in_keyword_known)}（{in_rate * 100:.1f}%），其余 {out_h}/{len(out_keyword_known)}（{out_rate * 100:.1f}%）",
                )
            )
    # Topic hits for the confirmed selections.
    for topic in sorted({_text(item.get("topic")) for item in ctx.selections if _text(item.get("topic"))}):
        if topic not in DEEP_TOPICS:
            continue
        products = ctx.topic_products(topic)
        in_known = [
            sid
            for sid in members
            if any(ctx.conclusive(sid, product_id) for product_id in products)
        ]
        out_known = [
            sid
            for sid in rest
            if any(ctx.conclusive(sid, product_id) for product_id in products)
        ]
        in_h = sum(1 for sid in members if any(ctx.has_positive(sid, product_id) for product_id in products))
        out_h = sum(1 for sid in rest if any(ctx.has_positive(sid, product_id) for product_id in products))
        if len(in_known) >= 2 and out_known:
            in_rate = in_h / len(in_known)
            out_rate = out_h / len(out_known)
            difference = in_rate - out_rate
            if difference >= 0.15 and in_rate >= 0.4:
                scored.append(
                    (
                        difference * (1 + math.log1p(in_h)),
                        f"专题“{TOPIC_LABELS.get(topic, topic)}”有已观测记录：本群 {in_h}/{len(in_known)}（{in_rate * 100:.1f}%），其余 {out_h}/{len(out_known)}（{out_rate * 100:.1f}%）",
                    )
                )
    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    return [text for _score, text in scored[:3]]


def _cohort_counterexamples(ctx: _Context, members: Sequence[str], differences: Sequence[str]) -> list[dict[str, str]]:
    member_set = set(members)
    result: list[dict[str, str]] = []
    # Re-derive the strongest categorical split from the rendered differences
    # is brittle; instead compare the most common member industry with rest.
    industries = Counter(
        _text((ctx.profile_by_id.get(sid) or {}).get("industry_l2"))
        for sid in members
        if _text((ctx.profile_by_id.get(sid) or {}).get("industry_l2"))
    )
    if industries:
        value, _count = min(industries.items(), key=lambda kv: (-kv[1], str(kv[0])))
        outside = [
            sid
            for sid in ctx.confirmed_ids
            if sid not in member_set and _text((ctx.profile_by_id.get(sid) or {}).get("industry_l2")) == value
        ]
        for subject_id in outside[:3]:
            result.append(
                {
                    "subject_id": subject_id,
                    "enterprise_name": ctx.subject_name(subject_id),
                    "why": f"同属二级行业“{value}”但不在本群，说明行业标签不是本群独有特征",
                }
            )
    selected_topics = sorted({_text(item.get("topic")) for item in ctx.selections if _text(item.get("topic"))})
    for topic in selected_topics[:2]:
        products = ctx.topic_products(topic)
        missing = [
            sid
            for sid in members
            if not any(ctx.has_positive(sid, product_id) for product_id in products)
        ]
        for subject_id in missing[:2]:
            result.append(
                {
                    "subject_id": subject_id,
                    "enterprise_name": ctx.subject_name(subject_id),
                    "why": f"本群成员但未查到“{TOPIC_LABELS.get(topic, topic)}”的已观测记录；缺报不等于没有该事实",
                }
            )
    return result[:5]


def _topic_question(topic: str, ctx: _Context, cohort_title: str) -> str:
    business = ctx.business or "本次业务"
    mapping = {
        "factory": f"{cohort_title}中哪些企业的工厂地址、工艺或检验配置与“{business}”的场景相同？没有工厂记录的企业如何核实其真实生产角色？",
        "channel": f"{cohort_title}的产品、渠道与国内外市场记录，哪些与“{business}”可复用的渠道场景重合？展示产品不等于采购标的。",
        "projects": f"{cohort_title}在公开项目中的角色、区域和采购方，哪些可以作为“{business}”的同场景案例？历史公开项目不等于当前需求。",
        "construction": f"{cohort_title}的建筑项目类型、区域和合同角色，哪些与“{business}”的项目场景一致？项目记录不等于全部在建项目。",
        "trade": f"{cohort_title}的历史出口商品、目的地和年份，哪些可以作为“{business}”的跨境案例背景？缺失年份不能当作零出口。",
        "food_chain": f"{cohort_title}的品牌与门店城市分布，哪些与“{business}”的门店场景可比？品牌店不等于法人自营店。",
        "estore": f"{cohort_title}的可比店铺、平台和月份销售，哪些变化值得与“{business}”进一步核对？缺报月份按未知处理，不按零销售。",
        "technology": f"{cohort_title}的专利、软著、标准和资质记录，哪些能支持“{business}”的能力说明？数量不等于竞争力或收入。",
        "office": f"{cohort_title}的注册地、办公地和实际布局是否一致？这对“{business}”的交付或服务半径意味着什么？",
        "organization": f"{cohort_title}的总分关系与分支机构，是否会改变对“{business}”客户范围的理解？总分支不能推为统一采购。",
        "workforce": f"{cohort_title}的年报从业人数、社保参保人数和经营规模，哪些可用于估计“{business}”的服务体量？三种口径不能混成一个员工数。",
        "performance": f"{cohort_title}的招聘、营收区间、利润和融资记录，哪些与“{business}”的服务阶段相关？区间不能折算成精确值。",
        "listed": f"{cohort_title}中有上市披露的企业，主营构成与“{business}”的关联是什么？仅适用于有披露的主体。",
        "investment": f"{cohort_title}的对外投资组合中，哪些被投企业、持股比例与认缴金额可核对？累计快照不等于本期间新增投资或投资收益。",
        "promotion": f"{cohort_title}的推广渠道与最后可观察推广时间说明了什么？没有推广花费、曝光或销售字段，不能推断投放金额或转化。",
        "website": f"{cohort_title}有哪些域名和官网模块可核对，哪些只是关联域名或仅有备案号？有标记不等于归属已核验。",
        "risk": f"{cohort_title}各法律公告、被执行、失信、限高与经营异常类别分别有哪些记录？类别独立，不合成信用风险评分。",
    }
    return mapping.get(
        topic,
        f"{cohort_title}在“{business}”下最值得核实的一项共同特征是什么？请用成员、分母和证据回答。",
    )


def _build_cohorts(ctx: _Context) -> None:
    # 1) Preserve user groups verbatim and in their submitted order.
    user_cohorts: list[dict[str, Any]] = []
    seen_user_keys: set[str] = set()
    for group in ctx.user_groups_raw:
        key = _text(group.get("cohort_key"))
        if not key or key in seen_user_keys:
            continue
        seen_user_keys.add(key)
        raw_ids = group.get("subject_ids") if isinstance(group.get("subject_ids"), list) else []
        members = sorted({_text(sid) for sid in raw_ids if _text(sid) in ctx.confirmed_set})
        ignored = sorted({_text(sid) for sid in raw_ids if _text(sid) and _text(sid) not in ctx.confirmed_set})
        evidence = {sid: [] for sid in members}
        user_cohorts.append(
            {
                "cohort_key": key,
                "title": key,
                "source": "user_group",
                "rule": "用户确认分组（meta.user_groups）；来自本地确认，不是 API 事实",
                "member_ids": members,
                "priority": 0,
                "evidence_for_member": evidence,
                "dimension": "user_group",
                "value": key,
                "caveat": "用户分组可能来自客户关系、业务线或人工判断；报告只按用户提供的成员统计，不改写其含义",
                "ignored_subject_ids": ignored,
            }
        )

    # 2) A confirmation-form selection may name a scope that is not present in
    # user_groups.  Turn that confirmed scope into a rule cohort with an
    # explicit note; never invent extra members.
    selection_cohorts: list[dict[str, Any]] = []
    for selection in ctx.selections:
        key = _text(selection.get("cohort_key"))
        if not key or key in seen_user_keys:
            continue
        raw_ids = selection.get("subject_ids") if isinstance(selection.get("subject_ids"), list) else []
        members = sorted({_text(sid) for sid in raw_ids if _text(sid) in ctx.confirmed_set})
        if not members:
            continue
        selection_cohorts.append(
            {
                "cohort_key": key,
                "title": key,
                "source": "rule",
                "rule": "确认单中的专题范围（selections.cohort_key + subject_ids）；未提供额外分组定义",
                "member_ids": members,
                "priority": 1,
                "evidence_for_member": {sid: [] for sid in members},
                "dimension": "selection_scope",
                "value": key,
                "caveat": "该群只复述确认单已选主体，不扩大范围，也不把专题范围写成用户客户分级",
                "ignored_subject_ids": [],
            }
        )
        seen_user_keys.add(key)

    # 3) Rule cohorts sorted and de-duplicated against the preserved groups.
    _build_auto_candidates(ctx)
    auto = _dedupe_auto_candidates(ctx.auto_candidates)
    existing_keys = {cohort["cohort_key"] for cohort in user_cohorts + selection_cohorts}
    auto = [candidate for candidate in auto if candidate["cohort_key"] not in existing_keys]
    cohorts = user_cohorts + selection_cohorts + auto

    for cohort in cohorts:
        members = list(dict.fromkeys(cohort.get("member_ids") or []))
        cohort["member_ids"] = members
        member_set = set(members)
        title = cohort.get("title") or cohort.get("cohort_key")
        differences = _difference_rows(ctx, cohort, members)
        counterexamples = _cohort_counterexamples(ctx, members, differences)
        selected_topics = sorted(
            {
                _text(item.get("topic"))
                for item in ctx.selections
                if _text(item.get("topic"))
                and (
                    _text(item.get("cohort_key")) == cohort["cohort_key"]
                    or bool(set(item.get("subject_ids") or []) & member_set)
                )
            }
        )
        if not selected_topics:
            selected_topics = [
                topic
                for topic in DEEP_TOPICS
                if len([sid for sid in members if any(ctx.has_positive(sid, pid) for pid in ctx.topic_products(topic))]) >= 2
            ][:2]
        questions = [_topic_question(topic, ctx, title) for topic in selected_topics[:2]]
        if not questions:
            questions = [
                f"{title}与同名单其他主体在行业、规模或地域上的差异，哪些应在下一次访谈中核实？",
                f"该群成员中哪些已有与“{ctx.business or '本次业务'}”相关的资料，哪些只有名称/行业标签？",
            ]
        evidence_ids: list[str] = []
        for subject_id in members:
            evidence_ids.extend(cohort.get("evidence_for_member", {}).get(subject_id, []))
        evidence_ids = list(dict.fromkeys(evidence_ids))
        evidence_ids, evidence_truncated = _cap_ids(evidence_ids, 100)
        representative = sorted(
            members,
            key=lambda sid: (
                -int((ctx.profile_by_id.get(sid) or {}).get("evidence_count") or 0),
                ctx.subject_name(sid),
                sid,
            ),
        )[:3]
        description = f"{title}（{len(members)} 家已确认主体）。规则：{cohort.get('rule')}。"
        if cohort.get("ignored_subject_ids"):
            description += f" 另有 {len(cohort['ignored_subject_ids'])} 个未确认主体未计入。"
        if differences:
            description += " 与其余主体的差异见下；差异是名单内描述统计，不是因果。"
        else:
            description += " 暂未发现相对其余主体足够强的结构性差异。"
        if cohort.get("caveat"):
            description += f" 边界：{cohort['caveat']}。"
        coverage_note = (
            f"成员 {len(members)} 家；基础画像可判断 "
            f"{sum(1 for sid in members if (ctx.profile_by_id.get(sid) or {}).get('industry_l2') or (ctx.profile_by_id.get(sid) or {}).get('size'))}"
            f" 家；用户分组与规则分群分列，一企可属多群。"
        )
        if evidence_truncated:
            coverage_note += " 证据引用只列前 100 条，完整清单见证据页。"
        ctx.cohorts.append(
            {
                "cohort_key": cohort["cohort_key"],
                "title": title,
                "subject_ids": members,
                "N": len(members),
                "source": cohort["source"],
                "rule": cohort.get("rule") or "",
                "description": description,
                "differences": differences,
                "counterexamples": counterexamples,
                "questions": questions,
                "coverage_note": coverage_note,
                "evidence_ids": evidence_ids,
                "evidence_ids_truncated": evidence_truncated,
                "representative_subject_ids": representative,
                "ignored_subject_ids": cohort.get("ignored_subject_ids", []),
            }
        )
        for subject_id in members:
            member_evidence, truncated = _cap_ids(cohort.get("evidence_for_member", {}).get(subject_id, []), 30)
            ctx.members.append(
                {
                    "cohort_key": cohort["cohort_key"],
                    "subject_id": subject_id,
                    "source": cohort["source"],
                    "cohort_source_label": (
                        "用户确认分组" if cohort["source"] == "user_group" else "规则分群"
                    ),
                    "evidence_ids": member_evidence,
                    "evidence_ids_truncated": truncated,
                }
            )

    # Update profiles with explicit user/rule group labels.  The raw source
    # columns remain only in core_analysis.local_labels.
    user_membership: dict[str, list[str]] = defaultdict(list)
    rule_membership: dict[str, list[str]] = defaultdict(list)
    for cohort in ctx.cohorts:
        target = user_membership if cohort["source"] == "user_group" else rule_membership
        for subject_id in cohort["subject_ids"]:
            target[subject_id].append(cohort["cohort_key"])
    for subject_id, profile in ctx.profile_by_id.items():
        user_keys = list(dict.fromkeys(user_membership.get(subject_id, [])))
        rule_keys = list(dict.fromkeys(rule_membership.get(subject_id, [])))
        profile["user_groups"] = user_keys
        profile["rule_groups"] = rule_keys
        profile["group_ids"] = user_keys + rule_keys
        profile["user_group"] = user_keys[0] if user_keys else ""
        profile["rule_group"] = rule_keys[0] if rule_keys else ""
        profile["group_id"] = user_keys[0] if user_keys else (rule_keys[0] if rule_keys else "")


# ---------------------------------------------------------------------------
# Distributions and actual intersections
# ---------------------------------------------------------------------------


DIMENSION_SOURCES = {
    "keywords": ["businessTags", "tagNames", "productCategoriesStatInfo", "industry.secondIndustry"],
    "industry": ["industry.secondIndustry", "industry.firstIndustry"],
    "industry_l1": ["industry.firstIndustry"],
    "industry_l2": ["industry.secondIndustry"],
    "industry_l3": ["industry.thirdIndustry"],
    "size": ["enterpriseSize"],
    "headcount_band": ["calEnterpriseScale", "enterpriseScaleAlgValue", "enterpriseSize"],
    "age_band": ["foundTime", "as_of"],
    "qualification": ["企业标签 flags"],
    "province": ["addressValue.province"],
    "city": ["addressValue.city"],
    "district": ["addressValue.district"],
    "enterprise_classification": ["enterpriseClassification"],
    "enterprise_type": ["enterpriseType"],
    "legal_form": ["enterpriseType"],
    "oper_status": ["operStatus"],
    "found_year": ["foundTime"],
    "user_group": ["meta.user_groups"],
    "rule_group": ["cohorts (rule-derived)"],
}


def _dimension_values(ctx: _Context, subject_id: str, dimension: str) -> tuple[list[str], bool]:
    profile = ctx.profile_by_id.get(subject_id) or {}
    multi = dimension in {"keywords", "user_group", "rule_group"}
    if dimension == "keywords":
        values = [item for item in (profile.get("keywords") or []) if _text(item)]
    elif dimension == "industry":
        values = [_text(profile.get("industry_l2") or profile.get("industry_l1"))]
    elif dimension in {"industry_l1", "industry_l2", "industry_l3"}:
        values = [_text(profile.get(dimension))]
    elif dimension == "size":
        values = [_text(profile.get("size"))]
    elif dimension == "headcount_band":
        values = [_text(profile.get("headcount_band"))]
    elif dimension == "age_band":
        values = [_text(profile.get("age_band"))]
    elif dimension in {"province", "city", "district"}:
        values = [_text(profile.get(dimension))]
    elif dimension == "enterprise_classification":
        values = [_text(profile.get("enterprise_classification"))]
    elif dimension == "enterprise_type":
        values = [_text(profile.get("enterprise_type"))]
    elif dimension == "legal_form":
        values = [_text(profile.get("legal_form"))]
    elif dimension == "oper_status":
        values = [_text(profile.get("oper_status"))]
    elif dimension == "found_year":
        values = [_text(profile.get("found_year"))]
    elif dimension == "user_group":
        values = [_text(item) for item in (profile.get("user_groups") or [])]
    elif dimension == "rule_group":
        values = [_text(item) for item in (profile.get("rule_groups") or [])]
    else:
        values = []
    cleaned = list(dict.fromkeys(value for value in values if value))
    return cleaned, multi


def _distribution_dimension(
    ctx: _Context,
    dimension: str,
    *,
    note: str = "",
    sources: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    N = len(ctx.confirmed_ids)
    if N == 0:
        return []
    values_by_subject: dict[str, list[str]] = {}
    multi = dimension in {"keywords", "user_group", "rule_group"}
    counts: Counter[str] = Counter()
    known_subjects: set[str] = set()
    for subject_id in ctx.confirmed_ids:
        values, is_multi = _dimension_values(ctx, subject_id, dimension)
        multi = multi or is_multi
        if values:
            known_subjects.add(subject_id)
            for value in values:
                counts[value] += 1
        values_by_subject[subject_id] = values
    known = len(known_subjects)
    source_fields = list(sources or DIMENSION_SOURCES.get(dimension, []))
    rows: list[dict[str, Any]] = []
    for value, hit in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])):
        rows.append(
            {
                "dimension": dimension,
                "value": value,
                "N": N,
                "A": N,
                "K": known,
                "H": hit,
                "unknown_count": N - known,
                "rate_known": round(hit / known, 6) if known else None,
                "rate_all": round(hit / N, 6) if N else None,
                "period": ctx.base_period_label,
                "cohort_key": "",
                "source_fields": source_fields,
                "note": note,
            }
        )
    if N - known > 0:
        rows.append(
            {
                "dimension": dimension,
                "value": "未知",
                "N": N,
                "A": N,
                "K": None,
                "H": None,
                "unknown_count": N - known,
                "rate_known": None,
                "rate_all": None,
                "period": ctx.base_period_label,
                "cohort_key": "",
                "source_fields": source_fields,
                "note": (
                    "无法判断该维度；未披露、未返回、未查询与真实空值均未按 0 计入。"
                    + (f" {note}" if note else "")
                ),
            }
        )
    return rows


def _qualification_distribution(ctx: _Context) -> list[dict[str, Any]]:
    N = len(ctx.confirmed_ids)
    if N == 0:
        return []
    rows: list[dict[str, Any]] = []
    for flag_key, label in QUALIFICATION_FLAGS:
        known = [profile for profile in ctx.profile_by_id.values() if profile.get(flag_key) is not None]
        K = len(known)
        if not K:
            continue
        hits = sum(1 for profile in known if profile.get(flag_key) is True)
        rows.append(
            {
                "dimension": "qualification",
                "value": label,
                "N": N,
                "A": N,
                "K": K,
                "H": hits,
                "unknown_count": N - K,
                "rate_known": round(hits / K, 6),
                # Unknown flags are neither source false nor zero.  H/N would
                # turn missing disclosures into negatives, so it is not shown.
                "rate_all": None,
                "period": ctx.base_period_label,
                "cohort_key": "",
                "source_fields": [f"flags.{flag_key}"],
                "note": "来源明确为“是”的计数；单项有自己的已知分母 K，未披露/未取得不按“否”计入。",
            }
        )
    return rows


def _scoped_district_distribution(ctx: _Context) -> list[dict[str, Any]]:
    """Registered districts scoped by city; never merge same-named districts."""
    N = len(ctx.confirmed_ids)
    if N == 0:
        return []
    counts: Counter[str] = Counter()
    known = 0
    for subject_id in ctx.confirmed_ids:
        city, _ = _dimension_values(ctx, subject_id, "city")
        district, _ = _dimension_values(ctx, subject_id, "district")
        if not city or not district:
            continue
        known += 1
        counts[f"{city[0]} / {district[0]}"] += 1
    source_fields = ["addressValue.city", "addressValue.district"]
    note = "注册区县按注册城市限定；同名区县不跨城市合并，城市未知或占位区县不补造具体区县。"
    rows: list[dict[str, Any]] = []
    for value, hit in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])):
        rows.append(
            {
                "dimension": "district",
                "value": value,
                "N": N,
                "A": N,
                "K": known,
                "H": hit,
                "unknown_count": N - known,
                "rate_known": round(hit / known, 6) if known else None,
                "rate_all": round(hit / N, 6) if N else None,
                "period": ctx.base_period_label,
                "cohort_key": "",
                "source_fields": source_fields,
                "note": note,
            }
        )
    if N - known > 0:
        rows.append(
            {
                "dimension": "district",
                "value": "未知",
                "N": N,
                "A": N,
                "K": None,
                "H": None,
                "unknown_count": N - known,
                "rate_known": None,
                "rate_all": None,
                "period": ctx.base_period_label,
                "cohort_key": "",
                "source_fields": source_fields,
                "note": "无法落到具体注册区县；未披露、城市未知或“市辖区”等占位值均未按 0 计入。",
            }
        )
    return rows


def _build_distributions(ctx: _Context) -> None:
    if not ctx.confirmed_ids:
        return
    keyword_note = "多标签维度，逐值计企业数；合计可大于 N。"
    if any(profile.get("keywords_truncated") for profile in ctx.profile_by_id.values()):
        keyword_note += (
            " 部分主体标签/产品词表被上游截断：只使用可单独解析的完整列表项作为已观察候选，"
            "不把截断 JSON 当一个词，也不把截断当作完整词表或无标签证明。"
        )
    if ctx.stage == OVERVIEW_STAGE:
        ctx.distributions.extend(
            _distribution_dimension(
                ctx, "industry_l2", note="注册国标行业大类；与行业门类分列，不混算层级。"
            )
        )
        ctx.distributions.extend(
            _distribution_dimension(
                ctx, "industry_l1", note="注册国标行业门类；与行业大类分列，不混算层级。"
            )
        )
        ctx.distributions.extend(
            _distribution_dimension(
                ctx, "legal_form", note="由注册企业类型归并的法定形式；不推断控股、集团或经营角色。"
            )
        )
        ctx.distributions.extend(
            _distribution_dimension(
                ctx, "enterprise_type", note="工商登记企业类型明细；与法定形式分列，不合并层级。"
            )
        )
        ctx.distributions.extend(
            _distribution_dimension(
                ctx, "oper_status", note="当前登记经营状态；注销、吊销、清算不并入在营（存续）。"
            )
        )
        ctx.distributions.extend(
            _distribution_dimension(
                ctx, "size", note="仅明确的大/中/小/微档位；员工人数区间另列，不折算档位。"
            )
        )
        ctx.distributions.extend(
            _distribution_dimension(
                ctx, "headcount_band", note="来源员工人数区间，保留原始区间标签；不折算规模档位、不合并重叠区间。"
            )
        )
        ctx.distributions.extend(_distribution_dimension(ctx, "keywords", note=keyword_note))
        ctx.distributions.extend(
            _distribution_dimension(
                ctx, "age_band", note="仅按完整成立日期与资料截至日计算；仅有年份/月份精度的不推断精确年龄。"
            )
        )
        ctx.distributions.extend(_qualification_distribution(ctx))
        ctx.distributions.extend(
            _distribution_dimension(ctx, "province", note="注册省份，不是办公地、销售地或项目地。")
        )
        ctx.distributions.extend(
            _distribution_dimension(ctx, "city", note="注册城市，不是办公地、销售地或项目地。")
        )
        ctx.distributions.extend(_scoped_district_distribution(ctx))
        return
    ctx.distributions.extend(_distribution_dimension(ctx, "keywords", note=keyword_note))
    ctx.distributions.extend(_distribution_dimension(ctx, "industry_l2", note="注册国标行业大类；行业层级不再重复相加。"))
    ctx.distributions.extend(_distribution_dimension(ctx, "industry_l1", note="注册国标行业门类。"))
    ctx.distributions.extend(_distribution_dimension(ctx, "size", note="企业指标口径的大/中/小/微；不用注册资本或员工数猜四档。"))
    ctx.distributions.extend(_distribution_dimension(ctx, "province", note="注册省份，不是办公地、销售地或项目地。"))
    ctx.distributions.extend(_distribution_dimension(ctx, "city", note="注册城市，不是办公地、销售地或项目地。"))
    ctx.distributions.extend(_distribution_dimension(ctx, "district", note="注册区县。"))
    ctx.distributions.extend(_distribution_dimension(ctx, "enterprise_classification", note="旷湖标签口径，不等于用户的终端/经销角色。"))
    ctx.distributions.extend(_distribution_dimension(ctx, "enterprise_type", note="工商登记企业类型。"))
    ctx.distributions.extend(_distribution_dimension(ctx, "oper_status", note="当前登记经营状态快照。"))
    ctx.distributions.extend(_distribution_dimension(ctx, "found_year", note="成立年份来自当前工商快照；按成立日期年份计数。"))
    if any(profile.get("user_groups") for profile in ctx.profile_by_id.values()):
        ctx.distributions.extend(_distribution_dimension(ctx, "user_group", note="用户确认分组，不是 API 事实；未属于任何用户分组记为未知。"))
    if any(profile.get("rule_groups") for profile in ctx.profile_by_id.values()):
        ctx.distributions.extend(_distribution_dimension(ctx, "rule_group", note="规则分群；一企可属多群，未归群不等于低价值。"))


def _cross_values(ctx: _Context, subject_id: str, dimension: str) -> list[str]:
    values, _multi = _dimension_values(ctx, subject_id, dimension)
    return values


def _cross_pair_rows(ctx: _Context, dimension_a: str, dimension_b: str) -> list[dict[str, Any]]:
    N = len(ctx.confirmed_ids)
    if N == 0:
        return []
    rows: list[dict[str, Any]] = []
    known_both: set[str] = set()
    cells: Counter[tuple[str, str]] = Counter()
    for subject_id in ctx.confirmed_ids:
        values_a = _cross_values(ctx, subject_id, dimension_a)
        values_b = _cross_values(ctx, subject_id, dimension_b)
        if not values_a or not values_b:
            continue
        known_both.add(subject_id)
        for value_a in values_a:
            for value_b in values_b:
                cells[(value_a, value_b)] += 1
    for (value_a, value_b), hit in sorted(cells.items(), key=lambda pair: (-pair[1], pair[0])):
        rows.append(
            {
                "dimension": f"{dimension_a}×{dimension_b}",
                "dimension_a": dimension_a,
                "dimension_b": dimension_b,
                "value": f"{value_a} / {value_b}",
                "value_a": value_a,
                "value_b": value_b,
                "N": N,
                "A": N,
                "K": len(known_both),
                "H": hit,
                "unknown_count": N - len(known_both),
                "rate_known": round(hit / len(known_both), 6) if known_both else None,
                "rate_all": round(hit / N, 6) if N else None,
                "period": ctx.base_period_label,
                "cohort_key": "",
                "source_fields": [
                    *DIMENSION_SOURCES.get(dimension_a, []),
                    *DIMENSION_SOURCES.get(dimension_b, []),
                ],
                "note": "实际交叉计数；不使用两个排行榜的第一名拼接。",
            }
        )
    if len(rows) > 300:
        rows = rows[:300]
        for row in rows:
            row["note"] += " 仅展示命中数前 300 个实际组合；完整数据见冻结 JSON。"
    return rows


def _cohort_cross_rows(ctx: _Context) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for cohort in ctx.cohorts:
        members = list(cohort.get("subject_ids") or [])
        if not members:
            continue
        cohort_N = len(members)
        for dimension in ("size", "industry_l1", "province", "keywords"):
            counts: Counter[str] = Counter()
            known = 0
            multi = dimension == "keywords"
            for subject_id in members:
                values = _cross_values(ctx, subject_id, dimension)
                if values:
                    known += 1
                    for value in values:
                        counts[value] += 1
            for value, hit in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:40]:
                rows.append(
                    {
                        "dimension": dimension,
                        "value": value,
                        "N": cohort_N,
                        "A": cohort_N,
                        "K": known,
                        "H": hit,
                        "unknown_count": cohort_N - known,
                        "rate_known": round(hit / known, 6) if known else None,
                        "rate_all": round(hit / cohort_N, 6) if cohort_N else None,
                        "period": ctx.base_period_label,
                        "cohort_key": cohort["cohort_key"],
                        "source_fields": DIMENSION_SOURCES.get(dimension, []),
                        "note": (
                            f"客群内同口径分布；成员 {cohort_N} 家，多标签逐值计。"
                            if multi
                            else f"客群内同口径分布；成员 {cohort_N} 家。"
                        ),
                    }
                )
            if cohort_N - known > 0:
                rows.append(
                    {
                        "dimension": dimension,
                        "value": "未知",
                        "N": cohort_N,
                        "A": cohort_N,
                        "K": None,
                        "H": None,
                        "unknown_count": cohort_N - known,
                        "rate_known": None,
                        "rate_all": None,
                        "period": ctx.base_period_label,
                        "cohort_key": cohort["cohort_key"],
                        "source_fields": DIMENSION_SOURCES.get(dimension, []),
                        "note": "该客群中无法判断该维度的成员；未按 0 计入。",
                    }
                )
    return rows


def _build_crosses(ctx: _Context) -> None:
    if not ctx.confirmed_ids:
        return
    if ctx.stage == OVERVIEW_STAGE:
        # Actual same-subject intersections only; never splice independent
        # rankings.  District is already city-scoped in the normalised profile.
        ctx.crosses.extend(_cross_pair_rows(ctx, "industry_l2", "size"))
        ctx.crosses.extend(_cross_pair_rows(ctx, "city", "industry_l2"))
        ctx.crosses.extend(_cross_pair_rows(ctx, "city", "district"))
        return
    for dimension_a, dimension_b in (
        ("industry_l2", "size"),
        ("industry_l1", "size"),
        ("province", "size"),
        ("keywords", "industry_l1"),
    ):
        ctx.crosses.extend(_cross_pair_rows(ctx, dimension_a, dimension_b))
    ctx.crosses.extend(_cohort_cross_rows(ctx))


# ---------------------------------------------------------------------------
# Topic metric specifications
# ---------------------------------------------------------------------------


def _spec(
    key: str,
    label: str,
    kind: str,
    fields: Sequence[str] = (),
    note: str = "",
    *,
    unit: str = "",
    value_key: str | None = None,
    label_key: str | None = None,
    flag_value: bool | None = None,
) -> dict[str, Any]:
    spec = {
        "key": key,
        "label": label,
        "kind": kind,
        "fields": list(fields),
        "note": note,
        "unit": unit,
        "value_key": value_key,
        "label_key": label_key,
    }
    if flag_value is not None:
        spec["flag_value"] = flag_value
    return spec


PATENT_LABELS = {
    "inventionAppPatentCount": "发明申请",
    "inventionLicPatentCount": "发明授权",
    "utilityModelPatentCount": "实用新型",
    "appearanceDesignPatentCount": "外观设计",
    "patentCount": "专利数量",
    "mainBusinessIncome": "主营收入",
    "mainBusinessCost": "主营成本",
    "mainBusinessRProfit": "主营利润",
    "mbiRatio": "收入比例",
    "mbcRatio": "成本比例",
    "mbrRatio": "利润比例",
    "grossRProfitRatio": "毛利率",
}


PRODUCT_SPECS: dict[str, list[dict[str, Any]]] = {
    "工商照面": [
        _spec("age", "成立年限（按资料时点）", "duration", ["foundTime"], "按资料时点减成立日期计算，仅近似；不是经营历史。", unit="年"),
        _spec("reg_capital", "注册资本", "sum", ["regCapital.value"], "保留来源币种/单位，不跨币种换算。"),
        _spec("oper_status_top", "经营状态", "top", ["operStatus"], "当前登记快照。"),
        _spec("enterprise_type_top", "企业类型", "top", ["enterpriseType"], "当前登记快照。"),
        _spec("province_top", "注册省份", "top", ["addressValue.province"], "注册地，不是办公地或销售地。"),
        _spec("city_top", "注册城市", "top", ["addressValue.city"], "注册地，不是办公地或销售地。"),
        _spec("industry_top", "二级行业", "top", ["industry.secondIndustry"], "国标行业登记口径。"),
    ],
    "企业标签": [
        _spec("business_tags", "主营业务标签", "list", ["businessTags"], "标签原文；不代表交易、产量或收入。"),
        _spec("classification_top", "标签角色", "top", ["enterpriseClassification"], "旷湖生产型/销售型，不等于用户角色。"),
        _spec("high_tech", "高新技术企业", "flag", ["isHighTechEnterprise"], "资质标签。"),
        _spec("specialized", "专精特新", "flag", ["isSpecializedAndNew"], "资质标签。"),
        _spec("specialized_giant", "专精特新小巨人", "flag", ["isSpecializedAndNewGiant"], "资质标签。"),
        _spec("stock", "上市标记", "flag", ["hasStock"], "上市标记，不代表当前市值或采购预算。"),
        _spec("scale_alg", "规模算法值", "top", ["enterpriseScaleAlgValue"], "辅助标签，不替代企业指标口径。"),
    ],
    "企业指标": [
        _spec("size_top", "企业规模", "top", ["enterpriseSize"], "大/中/小/微，规模主图口径。"),
        _spec("above_industry", "规上工业", "flag", ["isAboveScaleIndustry"], "规上标记。"),
        _spec("above_wholesale", "限上批发零售", "flag", ["isAboveScaleWholesaleRetail"], "限上标记。"),
        _spec("above_catering", "限上住宿餐饮", "flag", ["isAboveScaleAccommodationCatering"], "限上标记。"),
        _spec("above_service", "规上服务", "flag", ["isAboveScaleService"], "规上标记。"),
        _spec("micro", "微型企业标记", "flag", ["isMicroEnterprise"], "规模标记。"),
    ],
    "企业行业（国标）": [
        _spec("first_industry", "行业门类", "top", ["firstIndustry"], "国标行业。"),
        _spec("second_industry", "行业大类", "top", ["secondIndustry"], "国标行业。"),
        _spec("third_industry", "行业中类", "top", ["thirdIndustry"], "国标行业。"),
        _spec("fourth_industry", "行业小类", "top", ["fourthIndustry"], "国标行业。"),
    ],
    "企业产品标签": [
        _spec("product_tags", "产品标签", "list", ["tagNames"], "当前快照产品标签；不能证明交易、产量或收入。"),
    ],
    "企业简介": [
        _spec("description", "企业简介", "text", ["desc"], "原文摘录；只用于核对提供什么、服务谁、应用在哪。"),
    ],
    "工厂信息": [
        _spec("factory_city", "工厂城市", "top", ["factoryAddress.city"], "工厂地址快照。"),
        _spec("factory_province", "工厂省份", "top", ["factoryAddress.province"], "工厂地址快照。"),
        _spec("factory_types", "工厂类型", "list", ["factoryTypeList"], "工厂类型原文。"),
        _spec("technics", "工艺", "list", ["companyTechnicList"], "工艺原文；不等于产能或订单。"),
        _spec("oem_mode", "代工模式", "list", ["factoryControlOemMode"], "代工模式原文。"),
        _spec("proofing", "支持打样", "flag", ["isSupportProofing"], "打样支持标记。"),
        _spec("inspection", "检验配置", "list", ["factoryInspectionType", "inspectionGroup"], "检验配置原文。"),
        _spec("management_cert", "管理体系认证", "list", ["managementSystemCertification"], "认证原文。"),
        _spec("factory_area", "工厂面积", "latest", ["factoryAreaValue"], "按来源字段；无单位不猜。"),
        _spec("factory_scale", "工厂规模", "top", ["factoryScale"], "工厂规模原文。"),
        _spec("main_devices", "主要设备", "list", ["mainDeviceList"], "设备原文；不等于产能或采购需求。"),
    ],
    "工厂产品统计": [
        _spec("main_product_count", "主要产品数", "sum", ["mainProductCount"], "当前快照计数，不代表交易或产量。", unit="个"),
        _spec("service_brand_count", "服务品牌数", "sum", ["serviceBrandCount"], "当前快照计数。", unit="个"),
        _spec("product_categories", "产品类目统计", "breakdown", ["productCategoriesStatInfo"], "当前快照聚合，不代表交易、产量或收入。", value_key="value", label_key="name"),
        _spec("factory_tags", "产品标签", "list", ["tagNames"], "当前快照产品标签。"),
    ],
    "企业渠道信息": [
        _spec("product_count", "渠道产品数", "count", ["productList"], "展示产品数，不等于采购标的。"),
        _spec("channel_types", "渠道类型", "list", ["channelTypeList"], "渠道类型原文。"),
        _spec("trade_models", "贸易模式", "list", ["tradeModelList"], "贸易模式原文。"),
        _spec("domestic_markets", "国内主要市场", "list", ["domesticMainMarketList"], "销售区域不是注册地。"),
        _spec("foreign_markets", "海外主要市场", "list", ["foreignMainMarketList"], "销售区域不是注册地。"),
        _spec("foreign_market_count", "海外市场数", "count", ["foreignMainMarketValueList"], "公开记录披露的海外市场条目数。"),
        _spec("shop_num", "店铺数", "sum", ["shopNum"], "渠道快照计数。", unit="个"),
        _spec("brands", "产品品牌", "list", ["productBrandList"], "品牌原文。"),
    ],
    "企业招投标信息": [
        _spec("bid_role", "公告角色", "top", ["resultList.role", "role"], "公告角色原文。"),
        _spec("bid_type", "公告类型", "top", ["resultList.infoType", "infoType"], "公告类型原文。"),
        _spec("bid_region", "项目地区", "top", ["resultList.projectRegion", "projectRegion"], "公告地区。"),
        _spec("bid_amount", "项目金额", "sum", ["resultList.projectAmount", "projectAmount"], "按来源单位分组；不跨单位合计。"),
        _spec("bid_range", "公告日期范围", "range", ["resultList.publishDate", "publishDate"], "公告发布日期；公开来源无期间过滤。"),
        _spec("bid_customers", "采购方", "list", ["resultList.purchasingBidderList", "purchasingBidderList"], "公开公告中的采购方，不等于全部客户。"),
        _spec("bid_winners", "中标方", "list", ["resultList.winningBidderList", "winningBidderList"], "公开公告中的中标方。"),
    ],
    "企业经营关系图谱": [
        _spec("relation_customers", "招投标客户数", "count_distinct", ["biddingCustomers.customId", "customId"], "当前汇总的公开合作客户数。"),
        _spec("relation_suppliers", "招投标供应商数", "count_distinct", ["biddingSuppliers.nameId", "nameId"], "当前汇总的公开合作供应商数。"),
        _spec("cooperation_times", "累计合作次数", "sum", ["biddingCustomers.cooperationTimes", "biddingSuppliers.cooperationTimes"], "当前汇总，不是完整合作序列。", unit="次"),
        _spec("cooperation_amount", "累计合作金额", "sum", ["biddingCustomers.totalAmount", "biddingSuppliers.totalAmount"], "按来源单位分组。"),
        _spec("relation_customer_names", "合作客户名称", "list", ["biddingCustomers.customName", "customName"], "公开合作客户名称。"),
    ],
    "建筑工程项目明细": [
        _spec("project_type", "项目类型", "top", ["resultList.projectType", "projectType"], "项目类型原文。"),
        _spec("project_region", "项目地区", "top", ["resultList.region", "region"], "项目地区原文。"),
        _spec("project_investment", "项目总投资", "sum", ["resultList.totalInvestment", "totalInvestment"], "按来源单位分组；不是企业全部项目。"),
        _spec("project_names", "项目名称", "list", ["resultList.projectName", "projectName"], "项目记录名称。"),
    ],
    "建筑业项目合同信息": [
        _spec("contract_type", "合同类型", "top", ["resultList.contractType", "contractType"], "合同类型原文。"),
        _spec("contract_amount", "合同金额", "sum", ["resultList.contractAmount", "contractAmount"], "按来源单位分组。"),
        _spec("contract_range", "签约日期范围", "range", ["resultList.signingDate", "signingDate"], "签约日期；公开来源无期间过滤。"),
        _spec("contract_proprietor", "发包方", "list", ["resultList.proprietor", "proprietor"], "合同发包方原文。"),
        _spec("contract_contractor", "承包方", "list", ["resultList.contractingUnit", "contractingUnit"], "合同承包方原文。"),
    ],
    "企业外贸数据明细": [
        _spec("trade_range", "贸易日期范围", "range", ["resultList.tradeTime", "tradeTime"], "贸易记录日期；不是完整贸易流水。"),
        _spec("dest_country", "目的国", "top", ["resultList.destCountry", "destCountry"], "目的国原文。"),
        _spec("trade_product", "商品", "top", ["resultList.productName", "productName"], "商品原文。"),
        _spec("buyer_count", "买方数", "count_distinct", ["resultList.buyerName", "buyerName"], "公开明细中的买方数，不是客户数。"),
        _spec("hs_count", "HS编码数", "count_distinct", ["resultList.hsCode", "hsCode"], "HS编码数。"),
        _spec("orig_country", "原产国", "top", ["resultList.origCountry", "origCountry"], "原产国原文。"),
    ],
    "企业外贸订单地区": [
        _spec("dest_country_top", "目的国", "top", ["resultList.destCountry", "destCountry"], "目的国原文。"),
        _spec("order_count", "订单数", "sum", ["resultList.count", "count"], "公开来源汇总计数。", unit="单"),
        _spec("order_amount", "订单金额", "sum", ["resultList.amount", "amount"], "来源单位为美元。"),
        _spec("order_weight", "订单重量", "sum", ["resultList.weight", "weight"], "来源单位为千克。"),
    ],
    "企业外贸出口趋势": [
        _spec("export_range", "出口趋势年份", "range", [], "按来源记录年份；集合为当前快照，覆盖年份不保证。"),
        _spec("export_count", "出口记录数", "sum", ["exportTrend.count"], "按年记录数。"),
        _spec("export_amount", "出口金额", "sum", ["exportTrend.amount"], "来源单位为美元。"),
    ],
    "企业旗下餐饮品牌门店": [
        _spec("brand_count", "品牌数", "count_distinct", ["storeList.brandId", "brandId"], "同品牌只计一次。", unit="个"),
        _spec("store_total", "门店总数", "sum", ["storeTotal"], "品牌店不等于法人自营店。", unit="个"),
        _spec("brand_classification", "品牌分类", "top", ["storeList.brandClassification", "brandClassification"], "品牌分类原文。"),
        _spec("brand_provinces", "品牌门店省份", "breakdown", ["storeList.brandStoreProvinceStats"], "只返回前十条，企业摘要前十城不是全国。", value_key="count", label_key="province"),
        _spec("brand_cities", "品牌门店城市", "breakdown", ["storeList.brandStoreCityStats"], "只返回前十条，企业摘要前十城不是全国。", value_key="count", label_key="city"),
        _spec("brand_names", "品牌名称", "list", ["storeList.brandName", "brandName"], "品牌原文。"),
    ],
    "餐饮品牌门店统计": [
        _spec("stat_cities", "城市门店分布", "pairs", ["cityStatsList.city", "cityStatsList.count"], "按城市统计，公开来源仅披露前十条。", unit="个"),
        _spec("stat_provinces", "省份门店分布", "pairs", ["provinceStatsList.province", "provinceStatsList.count"], "按省份统计，公开来源仅披露前十条。", unit="个"),
        _spec("stat_store_total", "统计门店总数", "sum", ["cityStatsTotal"], "公开来源统计总数，不是企业总营收。", unit="个"),
    ],
    "企业国内外网店概况": [
        _spec("domestic_shops", "国内店铺数", "sum", ["domesticEshopCount"], "当前快照店铺概况。", unit="个"),
        _spec("foreign_shops", "海外店铺数", "sum", ["foreignEshopCount"], "当前快照店铺概况。", unit="个"),
        _spec("domestic_platforms", "国内平台", "list", ["domesticEshopPlatformList"], "平台原文。"),
        _spec("foreign_platforms", "海外平台", "list", ["foreignEshopPlatformList"], "平台原文。"),
        _spec("domestic_brands", "国内品牌", "list", ["domesticEshopBrandList"], "品牌原文。"),
        _spec("foreign_brands", "海外品牌", "list", ["foreignEshopBrandList"], "品牌原文。"),
        _spec("domestic_products", "国内商品数", "sum", ["domesticEshopProductCount"], "当前快照计数。", unit="个"),
        _spec("foreign_products", "海外商品数", "sum", ["foreignEshopProductCount"], "当前快照计数。", unit="个"),
    ],
    "软著明细": [
        _spec("software_count", "软著登记数", "count_distinct", ["resultList.srRegisterNum", "srRegisterNum"], "登记号去重；软著不等于对外销售。", unit="个"),
        _spec("software_names", "软件名称", "top", ["resultList.srSoftwareName", "srSoftwareName"], "软件名称原文。"),
        _spec("software_range", "登记日期范围", "range", ["resultList.srRegisterDate", "srRegisterDate"], "登记日期；公开来源无期间过滤。"),
    ],
    "专利统计": [
        _spec("patent_types", "专利类型分布（累计快照）", "breakdown", ["patentTypeStat"], "来源为累计快照，无业务年份；不是某年度计数。", unit="件"),
        _spec("patent_legal", "专利状态分布（累计快照）", "pairs", ["patentDivAppLegalStat.patentDivAppLegal", "patentDivAppLegalStat.patentCount"], "来源为累计快照，无业务年份。", unit="件"),
        _spec("patent_app_invention", "专利申请·发明", "pairs", ["patentTypeAppTimeStat.year", "patentTypeAppTimeStat.inventionAppPatentCount"], "仅使用该年度申请序列自身年份；不与其他类型相加。", unit="件"),
        _spec("patent_app_utility", "专利申请·实用新型", "pairs", ["patentTypeAppTimeStat.year", "patentTypeAppTimeStat.utilityModelPatentCount"], "仅使用该年度申请序列自身年份；不与其他类型相加。", unit="件"),
        _spec("patent_app_design", "专利申请·外观设计", "pairs", ["patentTypeAppTimeStat.year", "patentTypeAppTimeStat.appearanceDesignPatentCount"], "仅使用该年度申请序列自身年份；不与其他类型相加。", unit="件"),
        _spec("patent_app_licensed", "专利申请·发明授权", "pairs", ["patentTypeAppTimeStat.year", "patentTypeAppTimeStat.inventionLicPatentCount"], "仅使用该年度申请序列自身年份；不与其他类型相加。", unit="件"),
        _spec("patent_pub_invention", "专利公开·发明", "pairs", ["patentTypePubTimeStat.year", "patentTypePubTimeStat.inventionAppPatentCount"], "仅使用该年度公开序列自身年份；不与其他类型相加。", unit="件"),
        _spec("patent_pub_utility", "专利公开·实用新型", "pairs", ["patentTypePubTimeStat.year", "patentTypePubTimeStat.utilityModelPatentCount"], "仅使用该年度公开序列自身年份；不与其他类型相加。", unit="件"),
        _spec("patent_pub_design", "专利公开·外观设计", "pairs", ["patentTypePubTimeStat.year", "patentTypePubTimeStat.appearanceDesignPatentCount"], "仅使用该年度公开序列自身年份；不与其他类型相加。", unit="件"),
        _spec("patent_pub_licensed", "专利公开·发明授权", "pairs", ["patentTypePubTimeStat.year", "patentTypePubTimeStat.inventionLicPatentCount"], "仅使用该年度公开序列自身年份；不与其他类型相加。", unit="件"),
    ],
    "行业标准信息": [
        _spec("standard_count", "标准数", "count_distinct", ["resultList.stdStandardNumber", "stdStandardNumber"], "标准号去重。", unit="项"),
        _spec("standard_type", "标准类型", "top", ["resultList.stdStandardType", "stdStandardType"], "标准类型原文。"),
        _spec("standard_kind", "标准类别", "top", ["resultList.stdStandardKind", "stdStandardKind"], "标准类别原文。"),
        _spec("standard_status", "标准状态", "top", ["resultList.stdStandardStatus", "stdStandardStatus"], "标准状态原文。"),
        _spec("standard_range", "发布日期范围", "range", ["resultList.stdIssueDate", "stdIssueDate"], "发布日期；公开来源无期间过滤。"),
        _spec("standard_titles", "标准名称", "list", ["resultList.stdTitle", "stdTitle"], "标准名称原文。"),
    ],
    "资质证书明细": [
        _spec("cert_count", "证书数", "count_distinct", ["resultList.certId", "certId"], "证书ID去重。", unit="个"),
        _spec("cert_type", "证书类型", "top", ["resultList.certType", "certType"], "证书类型原文。"),
        _spec("cert_status", "证书状态", "top", ["resultList.certStatus", "certStatus"], "当前快照状态。"),
        _spec("cert_authority", "颁证机构", "top", ["resultList.certAuthority", "certAuthority"], "颁证机构原文。"),
        _spec("cert_publish_range", "颁证日期范围", "range", ["resultList.certPublishTime", "certPublishTime"], "颁证日期。"),
        _spec("cert_expire_range", "到期日期范围", "range", ["resultList.certExpireTime", "certExpireTime"], "证书到期日期。"),
    ],
    "办公地址统计": [
        _spec("office_cities", "办公城市分布", "breakdown", ["officeCityStats"], "当前快照；注册地、办公地、招聘地必须分开。", value_key="count", label_key="city", unit="个"),
        _spec("office_city_count", "办公城市数", "sum", ["cityCount"], "当前快照城市数。", unit="个"),
    ],
    "办公地址明细": [
        _spec("office_records", "办公地址数", "count_distinct", ["resultList.estateId", "estateId"], "按地址记录ID去重。", unit="个"),
        _spec("office_settle", "入驻类型", "top", ["resultList.officeSettleType", "officeSettleType"], "入驻类型原文。"),
        _spec("office_source", "地址来源", "top", ["resultList.officeSourceType", "officeSourceType"], "地址来源原文。"),
    ],
    "企业所属总公司查询": [
        _spec("parent_name", "总公司名称", "top", ["entDetail.parentEnterpriseName", "parentEnterpriseName"], "仅总分公司关系，不推为控股子公司或统一采购。"),
        _spec("parent_branch_count", "总公司分支机构数", "sum", ["parentEnterpriseBranchNum"], "总公司分支数量，不是本企业客户数。", unit="个"),
    ],
    "分支机构": [
        _spec("branch_count", "分支机构数", "count_distinct", ["resultList._id", "_id"], "分支机构记录ID去重。", unit="个"),
        _spec("branch_names", "分支机构名称", "list", ["resultList.name", "name"], "分支名称原文；分支不自动并入母公司。"),
        _spec("branch_range", "分支成立日期范围", "range", ["resultList.foundTime", "foundTime"], "成立日期只是字段日期。"),
    ],
    "企业经营规模": [
        _spec("annual_turnover", "年营业额", "latest", ["annualTurnover"], "当前快照字段，无统计年份；不能与工商年报同年口径混用。"),
        _spec("scale_top", "经营规模", "top", ["enterpriseScale"], "当前快照字段，不替代企业指标的企业规模。"),
    ],
    "工商年报": [
        _spec("ar_years", "年报年份", "years", [], "按 arYear 查询；不传年份时覆盖不保证。"),
        _spec("ar_employees", "年报从业人数", "latest", ["annualReportList.arEmployeesNum", "arEmployeesNum"], "年报披露值；缺失与 0 分开。", unit="人"),
        _spec("ar_revenue", "营业总收入", "latest", ["annualReportList.totalOperatingIncome", "totalOperatingIncome"], "按最新年报；不跨年求和。"),
        _spec("ar_main_revenue", "主营业务收入", "latest", ["annualReportList.mainOperatingIncome", "mainOperatingIncome"], "按最新年报。"),
        _spec("ar_net_profit", "净利润", "latest", ["annualReportList.netProfit", "netProfit"], "按最新年报。"),
        _spec("ar_profit", "利润总额", "latest", ["annualReportList.profit", "profit"], "按最新年报。"),
        _spec("ar_tax", "纳税总额", "latest", ["annualReportList.totalTax", "totalTax"], "按最新年报。"),
        _spec("ar_assets", "资产总额", "latest", ["annualReportList.totalAssets", "totalAssets"], "按最新年报。"),
        _spec("ar_liabilities", "负债总额", "latest", ["annualReportList.totalLiabilities", "totalLiabilities"], "按最新年报。"),
        _spec("ar_equity", "所有者权益", "latest", ["annualReportList.totalEquity", "totalEquity"], "按最新年报。"),
        _spec("ar_old_age", "年报养老保险人数", "latest", ["annualReportList.oldAgeInsuranceNum", "oldAgeInsuranceNum"], "年报披露口径，不是社保参保总数。", unit="人"),
    ],
    "社保信息": [
        _spec("social_year", "社保年份", "years", [], "默认最新一年；不能与年报从业人数混成一个员工数。"),
        _spec("old_age_insurance", "城镇职工养老保险人数", "latest", ["oldAgeInsuranceNum"], "单一险种参保人数，不是员工总数。", unit="人"),
        _spec("medical_insurance", "职工基本医疗保险人数", "latest", ["medicalInsuranceNum"], "单一险种参保人数。", unit="人"),
        _spec("unemployment_insurance", "失业保险人数", "latest", ["unemploymentInsuranceNum"], "单一险种参保人数。", unit="人"),
        _spec("injury_insurance", "工伤保险人数", "latest", ["employmentInjuryInsuranceNum"], "单一险种参保人数。", unit="人"),
        _spec("maternity_insurance", "生育保险人数", "latest", ["maternityInsuranceNum"], "单一险种参保人数。", unit="人"),
    ],
    "招聘明细": [
        _spec("job_count", "招聘岗位数", "count", ["resultList.recruitingName", "recruitingName"], "招聘记录数；招聘不等于净增员。", unit="个"),
        _spec("job_city", "招聘城市", "top", ["resultList.recruitingCity", "recruitingCity"], "招聘城市，不是注册地或办公地。"),
        _spec("job_education", "学历要求", "top", ["resultList.recruitingEducation", "recruitingEducation"], "学历要求原文。"),
        _spec("job_range", "发布日期范围", "range", ["resultList.recruitingPublishedTime", "recruitingPublishedTime"], "发布日期；公开来源无期间过滤。"),
        _spec("job_names", "招聘岗位", "list", ["resultList.recruitingName", "recruitingName"], "岗位原文。"),
    ],
    "经营实力": [
        _spec("income_years", "营收序列年份", "range", [], "按来源年度序列；公开来源无年份过滤。"),
        _spec("income_growth", "最近营收变化比例", "latest", ["incomeList.growth_rate", "growth_rate"], "来源比例原文；不折算精确营收。"),
        _spec("profit_growth", "最近利润变化比例", "latest", ["profitList.growth_rate", "growth_rate"], "来源比例原文。"),
        _spec("tax_growth", "最近纳税变化比例", "latest", ["taxList.growth_rate", "growth_rate"], "来源比例原文。"),
        _spec("capital_growth", "最近注册资本变化比例", "latest", ["registerCapitalList.growth_rate", "growth_rate"], "来源比例原文。"),
        _spec("contribute_growth", "最近实缴资本变化比例", "latest", ["contributeCapitalList.growth_rate", "growth_rate"], "来源比例原文。"),
    ],
    "融资信息": [
        _spec("financing_count", "融资次数", "sum", ["fpFinancingCount"], "融资次数，不代表采购预算。", unit="次"),
        _spec("financing_range", "融资日期范围", "range", ["fpFinancingList.financingTime", "financingTime"], "融资事件日期；公开来源无期间过滤。"),
        _spec("financing_series", "融资轮次", "top", ["fpFinancingList.financingSeries", "financingSeries"], "融资轮次原文。"),
        _spec("financing_amount", "融资金额", "sum", ["fpFinancingList.financingAmount", "financingAmount"], "按来源单位分组。"),
        _spec("investor_count", "投资方数", "count_distinct", ["fpFinancingList.investorList", "investorList"], "投资方条目数。", unit="个"),
    ],
    "上市公司主营构成分析表详情": [
        _spec("report_range", "报告期范围", "range", ["resultList.reportDate", "reportDate"], "报告期；仅上市披露主体。"),
        _spec("segment_income", "主营构成收入", "pairs", ["resultList.reportMainBusinessAnalysis.itemName", "resultList.reportMainBusinessAnalysis.mainBusinessIncome"], "按主营构成项目；同一收入的产品/地区拆分不能相加。", unit="元"),
        _spec("segment_ratio", "主营构成收入比例", "pairs", ["resultList.reportMainBusinessAnalysis.itemName", "resultList.reportMainBusinessAnalysis.mbiRatio"], "按主营构成项目；来源比例为百分数口径。", unit="%"),
        _spec("segment_type", "主营构成分类", "top", ["resultList.reportMainBusinessAnalysis.mainOpType", "mainOpType"], "主营构成分类原文。"),
    ],
    "对外投资": [
        _spec("outbound_total", "对外投资总数（累计快照）", "sum", ["total"], "公开来源累计对外投资数量，按主体相加；不按本报告期间截断，不是本期间新增投资。", unit="家"),
        _spec("portfolio_companies", "已披露被投资企业数", "count_distinct", ["resultList.name"], "按被投企业名称去重；仅已取得记录，分页截断时不提供完整计数；不等于集团全部成员。", unit="家"),
        _spec("portfolio_names", "被投资企业", "list", ["resultList.name"], "被投企业名称原文；仅已披露记录，不能推为控股或统一采购。"),
        _spec("portfolio_ratio", "对外投资持股比例（来源值）", "pairs", ["resultList.name", "resultList.ratio"], "按被投企业分别展示来源比例值；文档未声明单位，不换算为百分比，也不可相加。"),
        _spec("portfolio_amount", "认缴投资金额", "sum", ["resultList.subscriptionAmount"], "按来源币种分组；不是实缴、估值、投资收益或客户可动用资金；不得与存款或采购预算混算。"),
        _spec("portfolio_status", "被投资企业经营状态", "top", ["resultList.operStatus"], "被投企业当前登记状态原文；不是本企业信用风险结论。"),
        _spec("portfolio_listed", "被投资企业上市标记", "flag", ["resultList.isListed"], "被投企业上市标记原文；仅描述已披露记录。"),
        _spec("portfolio_found_range", "被投资企业成立日期范围", "range", ["resultList.foundTime"], "被投企业成立日期；不是投资发生日期。"),
    ],
    "推广情况": [
        _spec("last_promotion", "最后推广时间", "range", ["lastPrmtTime"], "每个主体最后一次可观察到的推广日期，汇总为名单内最早/最晚；不代表持续投放或当前在投。"),
        _spec("promotion_sources", "推广渠道", "list", ["prmtSources"], "推广渠道原文；渠道存在不等于有推广花费、曝光或转化。"),
        _spec("promotion_competitors", "推广竞品数量", "sum", ["prmtCompetitorsNumber"], "按主体披露的竞品计数相加；不是去重竞品数，不能推断投放预算。", unit="个"),
        _spec("promotion_links", "推广链接数量", "sum", ["prmtLinksNumber"], "按主体披露的链接计数相加；不是曝光、点击或成交，不能推断推广花费或销售额。", unit="个"),
    ],
    "域名信息": [
        _spec("domain_total", "备案域名总数（累计快照）", "sum", ["total"], "公开来源累计域名数量，按主体相加；不按本报告期间截断。", unit="个"),
        _spec("domain_count", "已披露域名数", "count_distinct", ["resultList.domainName"], "按域名去重；仅已取得记录，分页截断时不提供完整计数；关联域名不等于本企业官网。", unit="个"),
        _spec("domain_official", "标记为官网的主体", "flag", ["resultList.isHomePage"], "来源 isHomePage 标记；是官网标记不等于归属已核验或当前可访问。"),
        _spec("domain_official_count", "标记为官网的域名数", "count_flag", ["resultList.isHomePage"], "只统计已取得记录中的官网标记数；与其他域名分开，不把关联域名写成官网。", unit="个", flag_value=True),
        _spec("domain_related_count", "未标记为官网的域名数", "count_flag", ["resultList.isHomePage"], "只统计已取得记录中未标记为官网的域名数；未标记不等于不属于该企业。", unit="个", flag_value=False),
        _spec("domain_official_flags", "域名官网标记明细", "pairs", ["resultList.domainName", "resultList.isHomePage"], "按域名逐条展示来源 isHomePage 原值（1=标记为官网，0=未标记）；未标记不代表不属于该企业，标记也不等于归属已核验。"),
        _spec("domain_names", "已披露域名", "list", ["resultList.domainName"], "全部已披露域名；只有被来源标记的才是官网候选，不能把关联域名写成官网。"),
        _spec("domain_urls", "域名网址", "list", ["resultList.domainUrl"], "来源网址原文；不保证可访问或由本企业运营。"),
        _spec("domain_filings", "网站备案号", "list", ["resultList.websiteRecord"], "备案号原文；有备案号不等于域名由本企业实际运营。"),
        _spec("domain_filing_count", "已备案域名数", "count_distinct", ["resultList.websiteRecord"], "按备案号去重；仅已取得记录。", unit="个"),
        _spec("domain_audit_range", "域名审核时间范围", "range", ["resultList.filingAuditTime"], "来源审核日期；不是域名注册、上线或当前状态日期。"),
    ],
    "企业官网信息": [
        _spec("site_https", "官网 HTTPS 标记", "flag", ["domainHttps"], "来源模块标记；不等于全站安全合规。"),
        _spec("site_product", "官网产品/试用模块", "flag", ["domainApplyTrial"], "来源模块标记；不是实际销售或采购。"),
        _spec("site_solution", "官网解决方案模块", "flag", ["domainSolution"], "来源模块标记。"),
        _spec("site_case", "官网客户案例模块", "flag", ["domainCustomerCase"], "来源模块标记；案例数量与真伪需回原页核对。"),
        _spec("site_merchant", "官网招商加盟模块", "flag", ["domainMerchant"], "来源模块标记；不等于已开放加盟或可合作。"),
        _spec("site_app", "官网 App 下载模块", "flag", ["domainAppDownload"], "来源模块标记。"),
        _spec("site_english", "官网英文版", "flag", ["domainEnglishVersion"], "来源模块标记。"),
        _spec("site_login", "官网注册登录模块", "flag", ["domainLogin"], "来源模块标记。"),
    ],
    "法律诉讼风险概况": [
        _spec("court_total", "法院公告总数（累计快照）", "sum", ["caTotal"], "公开来源累计法院公告数，不按报告期间截断；公开记录不等于信用风险结论，各类别不能相加。", unit="条"),
        _spec("court_records", "法院公告记录数", "count_distinct", ["caList._id"], "按公告ID去重；仅统计确认窗口内已取得列表，不是累计总数；分页截断时不提供完整计数。", unit="条"),
        _spec("filing_total", "立案公告总数（累计快照）", "sum", ["caLianTotal"], "公开来源累计立案公告数，不按报告期间截断；公开记录不等于信用风险结论。", unit="条"),
        _spec("filing_records", "立案公告记录数", "count_distinct", ["caLianList._id"], "按公告ID去重；仅统计确认窗口内已取得列表，不是累计总数；分页截断时不提供完整计数。", unit="条"),
        _spec("hearing_total", "开庭公告总数（累计快照）", "sum", ["caKaitingTotal"], "公开来源累计开庭公告数，不按报告期间截断；公开记录不等于信用风险结论。", unit="条"),
        _spec("hearing_records", "开庭公告记录数", "count_distinct", ["caKaitingList._id"], "按公告ID去重；仅统计确认窗口内已取得列表，不是累计总数；分页截断时不提供完整计数。", unit="条"),
        _spec("judgment_total", "裁判文书总数（累计快照）", "sum", ["jdTotal"], "公开来源累计裁判文书数，不按报告期间截断；公开记录不等于信用风险结论。", unit="条"),
        _spec("judgment_records", "裁判文书记录数", "count_distinct", ["jdList._id"], "按文书ID去重；仅统计确认窗口内已取得列表，不是累计总数；分页截断时不提供完整计数。", unit="条"),
        _spec("enforcement_total", "被执行人总数（累计快照）", "sum", ["enforcementTotal"], "公开来源累计被执行人数，不按报告期间截断；公开记录不等于信用风险结论。", unit="条"),
        _spec("enforcement_records", "被执行人记录数", "count_distinct", ["enforcementList._id"], "按被执行记录ID去重；仅统计确认窗口内已取得列表，不是累计总数；分页截断时不提供完整计数。", unit="条"),
        _spec("dishonest_total", "失信被执行人总数（累计快照）", "sum", ["edTotal"], "公开来源累计失信被执行人数，不按报告期间截断；公开记录不等于信用风险结论。", unit="条"),
        _spec("dishonest_records", "失信被执行人记录数", "count_distinct", ["edList._id"], "按失信记录ID去重；仅统计确认窗口内已取得列表，不是累计总数；分页截断时不提供完整计数。", unit="条"),
        _spec("limited_total", "限制高消费总数（累计快照）", "sum", ["limitedTotal"], "公开来源累计限制高消费数，不按报告期间截断；公开记录不等于信用风险结论。", unit="条"),
        _spec("limited_records", "限制高消费记录数", "count_distinct", ["limitedList._id"], "按限高记录ID去重；仅统计确认窗口内已取得列表，不是累计总数；分页截断时不提供完整计数。", unit="条"),
        _spec("judgment_dates", "裁判文书发布日期范围", "range", ["jdList.jdPublishDate"], "发布日期原文；不是完整诉讼时间线。"),
        _spec("enforcement_dates", "被执行人立案日期范围", "range", ["enforcementList.efCaseCreateTime"], "立案日期原文；不是完整执行时间线。"),
        _spec("dishonest_dates", "失信被执行人立案日期范围", "range", ["edList.efDishonestCaseCreateTime"], "立案日期原文；不是完整失信时间线。"),
        _spec("limited_dates", "限制高消费立案日期范围", "range", ["limitedList.efCaseCreateTime"], "立案日期原文；不是完整限高时间线。"),
    ],
    "经营异常": [
        _spec("anomaly_total", "经营异常数量（累计快照）", "sum", ["anomalyCount"], "公开来源按主体披露的数量，包含历史上已移出记录；不等于当前仍在经营异常名录；真实0与未知分开。", unit="条"),
        _spec("anomaly_reasons", "列入经营异常原因", "list", ["anomalyList.createReason"], "列入原因原文；仅本报告窗口内已取得记录，不是全部历史。"),
        _spec("anomaly_authorities", "列入决定机关", "top", ["anomalyList.createAuthority"], "列入决定机关原文。"),
        _spec("anomaly_create_range", "列入日期范围", "range", ["anomalyList.createDate"], "本报告窗口内的列入日期；不是当前状态日期。"),
        _spec("anomaly_remove_reasons", "移出经营异常原因", "list", ["anomalyList.removeReason"], "本报告窗口内的移出原因原文；有移出记录不代表现已恢复正常经营。"),
        _spec("anomaly_remove_authorities", "移出决定机关", "top", ["anomalyList.removeAuthority"], "本报告窗口内的移出决定机关原文。"),
        _spec("anomaly_remove_range", "移出日期范围", "range", ["anomalyList.removeDate"], "本报告窗口内的移出日期；未返回移出日期时按未知处理，不推为仍在名录。"),
    ],
}


def _record_count(evidence: Sequence[Mapping[str, Any]]) -> int:
    record_ids = {
        _text(record.get("source_record_id"))
        for record in evidence
        if _ev_status(record) in {"observed", "zero"} and _text(record.get("source_record_id"))
    }
    record_ids = {record_id for record_id in record_ids if record_id and not record_id.startswith("root:")}
    if record_ids:
        return len(record_ids)
    return 1 if any(_ev_status(record) in {"observed", "zero"} for record in evidence) else 0


def _human_breakdown_label(key: Any) -> str:
    text = _text(key)
    return PATENT_LABELS.get(text, text.replace("_", " "))


def _breakdown_items(
    value: Any,
    *,
    value_key: str | None = None,
    label_key: str | None = None,
    sum_numeric: bool = False,
) -> list[tuple[str, float]]:
    result: list[tuple[str, float]] = []

    def numeric_child(item: Mapping[str, Any]) -> tuple[str, float] | None:
        label = _text(item.get(label_key)) if label_key else ""
        if sum_numeric:
            numbers = [
                number
                for key, raw in item.items()
                if key != label_key and not isinstance(raw, bool) and (number := _num(raw)) is not None
            ]
            if numbers and label:
                return label, float(sum(numbers))
            return None
        chosen_key = value_key
        if chosen_key is None:
            for key in ("count", "value", "patentCount", "shopNum", "amount"):
                if key in item:
                    chosen_key = key
                    break
        if chosen_key:
            number = _num(item.get(chosen_key))
            if number is not None:
                if not label:
                    for key in ("name", "city", "province", "itemName", "year", "patentDivAppLegal", "label"):
                        if _text(item.get(key)):
                            label = _text(item.get(key))
                            break
                if label:
                    return label, number
        return None

    def walk(item: Any) -> None:
        if isinstance(item, Mapping):
            pair = numeric_child(item)
            if pair:
                result.append(pair)
                return
            for key, child in item.items():
                if isinstance(child, (int, float)) and not isinstance(child, bool):
                    number = _num(child)
                    if number is not None:
                        result.append((_human_breakdown_label(key), number))
                elif isinstance(child, (list, dict)):
                    walk(child)
            return
        if isinstance(item, Sequence) and not isinstance(item, (str, bytes)):
            for child in item:
                walk(child)
            return

    walk(value)
    return result


def _pairs_from_records(
    evidence: Sequence[Mapping[str, Any]],
    label_field: str,
    value_field: str,
) -> dict[str, tuple[float, list[Mapping[str, Any]]]]:
    grouped: dict[str, dict[str, Mapping[str, Any]]] = defaultdict(dict)
    for record in evidence:
        record_id = _text(record.get("source_record_id"))
        if not record_id:
            continue  # A label/value pair needs a shared source record.
        path = _text(record.get("source_field"))
        if _field_matches(path, label_field):
            grouped[record_id]["label"] = record
        elif _field_matches(path, value_field):
            grouped[record_id]["value"] = record
    amounts: dict[str, float] = defaultdict(float)
    witnesses: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for pair in grouped.values():
        if "label" not in pair or "value" not in pair:
            continue
        label = _ev_text(pair["label"])
        amount = _ev_number(pair["value"])
        if label and amount is not None:
            amounts[label] += amount[0]
            witnesses[label].extend((pair["label"], pair["value"]))
    return {label: (total, witnesses[label]) for label, total in amounts.items()}


def _obs(
    *,
    value: Any = None,
    numeric: float | int | None = None,
    unit: str = "",
    source_field: str = "",
    evidence_ids: Sequence[str] = (),
    period: str = "",
    labels: Sequence[str] = (),
    items: Sequence[str] = (),
    sub_label: str = "",
    note: str = "",
    partial: bool = False,
) -> dict[str, Any]:
    return {
        "value": value,
        "numeric": numeric,
        "unit": unit,
        "source_field": source_field,
        "evidence_ids": list(dict.fromkeys(evidence_ids)),
        "period": period,
        "labels": list(dict.fromkeys(label for label in labels if label)),
        "items": list(dict.fromkeys(item for item in items if item)),
        "sub_label": sub_label,
        "note": note,
        "partial": partial,
    }


def _subject_observations(
    ctx: _Context,
    subject_id: str,
    product_id: str,
    spec: Mapping[str, Any],
) -> list[dict[str, Any]]:
    all_evidence = [
        record
        for record in ctx.evidence_by_subject.get(subject_id, [])
        if _text(record.get("product_id")) == product_id
        and _ev_status(record) in {"observed", "zero", "truncated"}
    ]
    evidence = [record for record in all_evidence if _ev_status(record) in {"observed", "zero"}]
    fields = [str(item) for item in spec.get("fields") or []]
    kind = str(spec.get("kind") or "")
    unit_hint = str(spec.get("unit") or "")
    observations: list[dict[str, Any]] = []

    if not all_evidence:
        return observations

    if kind == "count_flag":
        wanted = bool(spec.get("flag_value", True))
        known_records: list[Mapping[str, Any]] = []
        matched: list[Mapping[str, Any]] = []
        for record in evidence:
            source_field = _text(record.get("source_field"))
            if fields and not any(_field_matches(source_field, field) for field in fields):
                continue
            flag = _yes_no(_ev_raw(record))
            if flag is None:
                continue
            known_records.append(record)
            if flag is wanted:
                matched.append(record)
        if known_records:
            observations.append(
                _obs(
                    value=len(matched),
                    numeric=len(matched),
                    unit=unit_hint or "个",
                    source_field="、".join(fields),
                    evidence_ids=[_ev_id(record) for record in known_records if _ev_id(record)],
                    period=_metric_period(ctx, known_records, product_id),
                    note="只统计已取得记录中的标记数，不当作完整总数；标记不等于归属已验证。",
                )
            )
        return observations

    if kind in {"sum", "count", "count_distinct"}:
        unit_totals: dict[str, float] = defaultdict(float)
        ids: list[str] = []
        fields_used: list[str] = []
        records_used: list[Mapping[str, Any]] = []
        occurred = False
        for field in fields:
            values = [
                record
                for record in evidence
                if _field_matches(_text(record.get("source_field")), field)
            ]
            if not values:
                continue
            fields_used.append(field)
            records_used.extend(values)
            partial_values = [record for record in values if _record_is_partial(record)]
            if kind in {"count", "count_distinct"} and partial_values:
                labels: list[str] = []
                for record in values:
                    current, _complete = _labels_from_record(record, limit=200)
                    labels.extend(current)
                observations.append(
                    _obs(
                        value=None,
                        unit=unit_hint,
                        source_field=field,
                        evidence_ids=[_ev_id(record) for record in values if _ev_id(record)],
                        period=_metric_period(ctx, values, product_id),
                        labels=labels,
                        note=(
                            "列表被截断或只取得部分页；只保留可单独解析的完整项作为已观察候选，"
                            "不提供完整计数，也不据此判断无该项。"
                        ),
                        partial=True,
                    )
                )
                continue
            if kind == "sum":
                for record in values:
                    number = _ev_number(record)
                    if number is None:
                        continue
                    occurred = True
                    unit_totals[number[1] or unit_hint or ""] += number[0]
                    ids.append(_ev_id(record))
            elif kind == "count":
                labels, _complete = _labels_from_record(values[0], limit=200)
                count = len(labels) if labels else (1 if not _is_missing(_ev_raw(values[0])) else 0)
                if count:
                    occurred = True
                    unit_totals[unit_hint or ""] += count
                    ids.extend(_ev_id(record) for record in values)
            else:
                seen: set[str] = set()
                for record in values:
                    labels, _complete = _labels_from_record(record, limit=200)
                    for label in labels:
                        seen.add(label)
                if seen:
                    occurred = True
                    unit_totals[unit_hint or ""] += len(seen)
                    ids.extend(_ev_id(record) for record in values)
        if occurred:
            for unit, total in unit_totals.items():
                observations.append(
                    _obs(
                        value=_num_out(total),
                        numeric=_num_out(total),
                        unit=unit,
                        source_field="、".join(fields_used),
                        evidence_ids=ids,
                        period=_metric_period(ctx, records_used, product_id),
                    )
                )
        return observations

    if kind in {"top", "list", "text", "latest", "flag", "duration", "range", "months", "years"}:
        if kind == "flag":
            known = False
            truth = False
            ids: list[str] = []
            fields_used: list[str] = []
            records_used: list[Mapping[str, Any]] = []
            for field in fields:
                values = [record for record in evidence if _field_matches(_text(record.get("source_field")), field)]
                for record in values:
                    flag = _yes_no(_ev_raw(record))
                    if flag is None:
                        continue
                    known = True
                    fields_used.append(field)
                    ids.append(_ev_id(record))
                    records_used.append(record)
                    truth = truth or flag
            if known:
                observations.append(
                    _obs(
                        value=truth,
                        numeric=1 if truth else 0,
                        unit="",
                        source_field="、".join(dict.fromkeys(fields_used)),
                        evidence_ids=ids,
                        period=_metric_period(ctx, records_used, product_id),
                    )
                )
            return observations

        if kind == "range":
            values: list[str] = []
            ids: list[str] = []
            fields_used: list[str] = []
            records_used: list[Mapping[str, Any]] = []
            for record in all_evidence:
                source_field = _text(record.get("source_field"))
                if fields and not any(_field_matches(source_field, field) for field in fields):
                    continue
                granularity, time_value = _ev_time(record)
                raw = _ev_raw(record)
                parsed = _parse_date(raw) or _parse_date(time_value)
                if parsed:
                    values.append(parsed.isoformat())
                    fields_used.append(source_field)
                    ids.append(_ev_id(record))
                    records_used.append(record)
            if values:
                values.sort()
                observations.append(
                    _obs(
                        value=f"{values[0]}~{values[-1]}",
                        source_field="、".join(dict.fromkeys(fields_used)),
                        evidence_ids=ids,
                        period=_metric_period(ctx, records_used, product_id),
                    )
                )
            return observations

        if kind in {"months", "years"}:
            items: list[str] = []
            ids: list[str] = []
            records_used: list[Mapping[str, Any]] = []
            for record in all_evidence:
                granularity, time_value = _ev_time(record)
                if not time_value:
                    continue
                if kind == "months" and granularity == "month":
                    items.append(time_value)
                    records_used.append(record)
                elif kind == "years" and granularity in {"year", "month", "day"}:
                    items.append(time_value[:4])
                    records_used.append(record)
            if items:
                items = sorted(set(items))
                observations.append(
                    _obs(
                        value=len(items),
                        numeric=len(items),
                        unit="个",
                        source_field="business_time",
                        evidence_ids=ids,
                        period=(
                            f"{items[0]}~{items[-1]}"
                            if items
                            else _snapshot_period_label(records_used)
                        ),
                        items=items,
                    )
                )
            return observations

        if kind == "duration":
            ids: list[str] = []
            for record in all_evidence:
                raw = _ev_raw(record)
                parsed = _parse_date(raw)
                if parsed and parsed <= ctx.as_of_date:
                    ids.append(_ev_id(record))
                    observations.append(
                        _obs(
                            value=int((ctx.as_of_date - parsed).days // 365.25),
                            numeric=int((ctx.as_of_date - parsed).days // 365.25),
                            unit=unit_hint or "年",
                            source_field=_text(record.get("source_field")),
                            evidence_ids=ids,
                            period=_metric_period(ctx, [record], product_id),
                        )
                    )
                    break
            return observations

        if kind in {"top", "list"}:
            labels_all: list[str] = []
            ids_all: list[str] = []
            records_used: list[Mapping[str, Any]] = []
            partial = False
            for record in all_evidence:
                source_field = _text(record.get("source_field"))
                if fields and not any(_field_matches(source_field, field) for field in fields):
                    continue
                labels, complete = _labels_from_record(record, limit=200)
                if not complete:
                    partial = True
                labels_all.extend(labels)
                ids_all.append(_ev_id(record))
                records_used.append(record)
            if labels_all:
                labels_all = list(dict.fromkeys(labels_all))
                observations.append(
                    _obs(
                        value="、".join(labels_all[:20]),
                        unit=unit_hint,
                        source_field="、".join(fields),
                        evidence_ids=ids_all,
                        period=_metric_period(ctx, records_used, product_id),
                        labels=labels_all,
                        note=(
                            "来源列表被截断或只取得部分页：仅保留可单独解析的完整项，"
                            "不构成完整词表或无该项证明。"
                            if partial
                            else ""
                        ),
                        partial=partial,
                    )
                )
            return observations

        # latest: one observation from the most recent record that has a value.
        candidates: list[tuple[str, Mapping[str, Any]]] = []
        for record in all_evidence:
            source_field = _text(record.get("source_field"))
            if fields and not any(_field_matches(source_field, field) for field in fields):
                continue
            if _is_missing(_ev_raw(record)):
                continue
            candidates.append((_time_sort_key(record), record))
        if candidates:
            candidates.sort(key=lambda pair: pair[0])
            record = candidates[-1][1]
            labels, complete = _labels_from_record(record, limit=20)
            numeric = _ev_number(record)
            value: Any
            if kind == "latest" and numeric is not None:
                value = _num_out(numeric[0])
                observations.append(
                    _obs(
                        value=value,
                        numeric=value,
                        unit=numeric[1] or unit_hint,
                        source_field=_text(record.get("source_field")),
                        evidence_ids=[_ev_id(record)],
                        period=_metric_period(ctx, [record], product_id),
                        note="取该主体最新一条记录；不跨年份求和。",
                        partial=not complete,
                    )
                )
            else:
                text_value = "、".join(labels) if labels else _ev_text(record)
                observations.append(
                    _obs(
                        value=text_value,
                        unit=unit_hint,
                        source_field=_text(record.get("source_field")),
                        evidence_ids=[_ev_id(record)],
                        period=_metric_period(ctx, [record], product_id),
                        labels=labels or ([text_value] if text_value else []),
                        note=(
                            "取该主体最新一条记录。"
                            + ("" if complete else " 该列表/文本被截断，只保留可解析的完整项。")
                        ),
                        partial=not complete,
                    )
                )
            return observations

    if kind in {"breakdown", "breakdown_sum"}:
        items: list[tuple[str, float]] = []
        ids: list[str] = []
        records_used: list[Mapping[str, Any]] = []
        for field in fields:
            for record in evidence:
                if not _field_matches(_text(record.get("source_field")), field):
                    continue
                ids.append(_ev_id(record))
                records_used.append(record)
                items.extend(
                    _breakdown_items(
                        _ev_raw(record),
                        value_key=spec.get("value_key"),
                        label_key=spec.get("label_key"),
                        sum_numeric=(kind == "breakdown_sum"),
                    )
                )
        if items:
            totals: dict[str, float] = defaultdict(float)
            for label, number in items:
                totals[label] += number
            for label, total in totals.items():
                observations.append(
                    _obs(
                        value=_num_out(total),
                        numeric=_num_out(total),
                        unit=unit_hint,
                        source_field="、".join(fields),
                        evidence_ids=ids,
                        period=(
                            label
                            if re.fullmatch(r"(?:19|20)\d{2}", label)
                            else _metric_period(ctx, records_used, product_id)
                        ),
                        sub_label=label,
                    )
                )
            return observations

    if kind == "pairs":
        if len(fields) >= 2:
            pairs = _pairs_from_records(evidence, fields[0], fields[1])
            if pairs:
                for label, (total, records_used) in pairs.items():
                    ids = [_ev_id(record) for record in records_used]
                    observations.append(
                        _obs(
                            value=_num_out(total),
                            numeric=_num_out(total),
                            unit=unit_hint,
                            source_field="、".join(fields),
                            evidence_ids=ids,
                            period=(
                                label
                                if re.fullmatch(r"(?:19|20)\d{2}", label)
                                else _metric_period(ctx, records_used, product_id)
                            ),
                            sub_label=label,
                        )
                    )
        return observations

    return observations


def _summary_metric_rows(
    ctx: _Context,
    *,
    product_id: str,
    spec: Mapping[str, Any],
    observations_by_subject: Mapping[str, Sequence[Mapping[str, Any]]],
    scope_ids: Sequence[str],
    eligible_ids: Sequence[str],
    conclusive_ids: Sequence[str],
    N: int,
) -> list[dict[str, Any]]:
    topic = _text((ROUTES.get(product_id) or {}).get("topic"))
    product_name = PRODUCT_NAME_BY_ID.get(product_id, product_id)
    kind = str(spec.get("kind") or "")
    unit_hint = str(spec.get("unit") or "")
    conclusive_set = set(conclusive_ids)
    observations = {
        subject_id: list(items)
        for subject_id, items in observations_by_subject.items()
        if items and subject_id in conclusive_set
    }
    K = sum(1 for subject_id in conclusive_ids if observations.get(subject_id))
    A = len(eligible_ids)
    if K == 0:
        return []
    all_obs = [item for items in observations.values() for item in items]
    evidence_ids, truncated = _cap_ids(
        (evidence_id for item in all_obs for evidence_id in item.get("evidence_ids") or []),
        60,
    )
    period = next((str(item.get("period")) for item in all_obs if item.get("period")), "") or (
        ctx.base_period_label
        if topic in BASE_TOPICS
        else "资料快照（取得日未知，非统计年度）"
    )
    source_fields = list(dict.fromkeys(str(item.get("source_field")) for item in all_obs if item.get("source_field")))
    source_field = "、".join(source_fields)
    note = str(spec.get("note") or "")
    note = (note + " " if note else "") + "K=可判断主体，H=有正/已观测记录的主体；汇总只覆盖已取得证据。"
    if any(item.get("partial") for item in all_obs):
        note += (
            " 部分来源列表被截断或只取得部分页：只把可单独解析的完整项作为已观察候选，"
            "不提供完整计数，也不据此判断无该项。"
        )

    rows: list[dict[str, Any]] = []

    def base_row(
        metric: str,
        value: Any,
        unit: str,
        H: int | None,
        K_value: int | None = K,
        *,
        note_extra: str = "",
        sub: str = "",
        period_value: str | None = None,
    ) -> None:
        rows.append(
            {
                "row_kind": "summary",
                "cohort_key": "",
                "topic": topic,
                "subject_id": "",
                "product_id": product_id,
                "product_name": product_name,
                "metric": metric + (f"·{sub}" if sub else ""),
                "value": value,
                "unit": unit,
                "period": period_value or period,
                "N": N,
                "A": A,
                "K": K_value,
                "H": H,
                "unknown_count": A - (K_value or 0),
                "rate_known": round(H / K_value, 6) if H is not None and K_value else None,
                "rate_all": round(H / N, 6) if H is not None and N else None,
                "denominator": "A=该产品已纳入且可判断范围；K=其中可判断；H=命中/已观测",
                "source_field": source_field,
                "evidence_ids": evidence_ids,
                "evidence_ids_truncated": truncated,
                "note": (note + (" " + note_extra if note_extra else "")).strip(),
            }
        )

    if kind in {"sum", "count", "count_distinct", "count_flag"}:
        by_unit: dict[str, float] = defaultdict(float)
        hit_subjects: dict[str, set[str]] = defaultdict(set)
        for subject_id, items in observations.items():
            for item in items:
                numeric = _num(item.get("numeric"))
                if numeric is None:
                    continue
                unit = str(item.get("unit") or unit_hint or "")
                by_unit[unit] += numeric
                if numeric != 0:
                    hit_subjects[unit].add(subject_id)
        for unit, total in sorted(by_unit.items()):
            base_row(
                str(spec.get("label") or spec.get("key") or "指标"),
                _num_out(total),
                unit,
                len(hit_subjects.get(unit, set())),
                note_extra="加总口径见来源字段；不等于市场总量。",
            )
        return rows

    if kind == "flag":
        known = [item for items in observations.values() for item in items]
        true_count = sum(1 for item in known if item.get("value") is True or item.get("numeric") == 1)
        base_row(
            str(spec.get("label") or spec.get("key") or "标记"),
            true_count,
            "家",
            true_count,
            note_extra="K 为有该标记明示值的主体；H 为标记为“是”的主体。",
        )
        return rows

    if kind in {"range", "months", "years"}:
        if kind == "range":
            starts: list[str] = []
            ends: list[str] = []
            for item in all_obs:
                value = _text(item.get("value"))
                if "~" in value:
                    start, end = value.split("~", 1)
                    starts.append(start)
                    ends.append(end)
            if starts:
                base_row(
                    str(spec.get("label") or spec.get("key") or "区间"),
                    f"{min(starts)}~{max(ends)}",
                    "",
                    K,
                    K,
                    note_extra="只列已取得记录的最早/最晚日期；不是完整历史序列。",
                )
        else:
            items: set[str] = set()
            for item in all_obs:
                items.update(str(value) for value in item.get("items") or [])
            if items:
                ordered = sorted(items)
                base_row(
                    str(spec.get("label") or spec.get("key") or "时间"),
                    len(ordered),
                    "个",
                    K,
                    K,
                    note_extra=f"覆盖 {ordered[0]}~{ordered[-1]}；集合为已取得记录，不保证完整。",
                )
        return rows

    if kind in {"latest", "duration"}:
        numeric_values = [
            _num(item.get("numeric"))
            for item in all_obs
            if _num(item.get("numeric")) is not None
        ]
        if numeric_values:
            median = _median([float(value) for value in numeric_values])
            base_row(
                str(spec.get("label") or spec.get("key") or "数值"),
                _num_out(median),
                unit_hint or next((str(item.get("unit")) for item in all_obs if item.get("unit")), ""),
                K,
                K,
                note_extra=f"名单内中位数；范围 {_num_out(min(numeric_values))}~{_num_out(max(numeric_values))}；逐企值见明细。",
            )
        else:
            labels = Counter(label for item in all_obs for label in item.get("labels") or [])
            if labels:
                top_value, top_count = min(labels.items(), key=lambda kv: (-kv[1], str(kv[0])))
                base_row(
                    str(spec.get("label") or spec.get("key") or "文本"),
                    top_value,
                    "",
                    top_count,
                    K,
                    note_extra="汇总展示计数最高的一个资料值；不代表唯一结论或主导地位。",
                )
        return rows

    if kind in {"top", "list", "text"}:
        if kind == "text":
            base_row(
                str(spec.get("label") or spec.get("key") or "文本"),
                K,
                "家",
                K,
                K,
                note_extra="K 为有文本记录的主体数；原文保留在企业明细。",
            )
            return rows
        labels = Counter(label for item in all_obs for label in item.get("labels") or [])
        if labels:
            top_value, top_count = min(labels.items(), key=lambda kv: (-kv[1], str(kv[0])))
            base_row(
                str(spec.get("label") or spec.get("key") or "标签"),
                top_value,
                "",
                top_count,
                K,
                note_extra="汇总展示计数最高的一个资料值；多标签逐值计，不代表唯一或主导。",
            )
        return rows

    if kind in {"breakdown", "breakdown_sum", "pairs"}:
        grouped: dict[tuple[str, str], list[tuple[str, Mapping[str, Any]]]] = defaultdict(list)
        for subject_id, items in observations.items():
            for item in items:
                sub = _text(item.get("sub_label"))
                unit = _text(item.get("unit"))
                grouped[(sub, unit)].append((subject_id, item))
        for (sub, unit), items in sorted(
            grouped.items(),
            key=lambda pair: (-sum(_num(item.get("numeric")) or 0 for _sid, item in pair[1]), pair[0]),
        ):
            total = sum(_num(item.get("numeric")) or 0 for _sid, item in items)
            hit_subjects = {
                subject_id
                for subject_id, item in items
                if (_num(item.get("numeric")) or 0) != 0
            }
            value_subjects = {subject_id for subject_id, _item in items}
            group_period = next((_text(item.get("period")) for _sid, item in items if _text(item.get("period"))), "")
            base_row(
                str(spec.get("label") or spec.get("key") or "分组"),
                _num_out(total),
                unit or unit_hint,
                len(hit_subjects),
                len(value_subjects),
                note_extra="分组明细来自来源字段；只列已取得记录；H/K 为独立主体数。",
                sub=sub,
                period_value=group_period or None,
            )
        return rows

    return rows


def _queried_coverage(record: Mapping[str, Any] | None) -> bool:
    """The ledger also emits catalogue rows for products it never called."""
    return _text((record or {}).get("state")) not in {"", "not_queried", "not_applicable"}


def _product_scope(
    ctx: _Context, product_id: str
) -> tuple[set[str], set[str], set[str], set[str]]:
    """Return (scope, eligible, conclusive, hit) subject sets for one product."""
    topic = _text((ROUTES.get(product_id) or {}).get("topic"))
    selected: set[str] = set()
    for selection in ctx.selections:
        if _text(selection.get("topic")) != topic:
            continue
        product_ids = selection.get("product_ids") or []
        if product_id not in {_text(item) for item in product_ids}:
            continue
        for subject_id in selection.get("subject_ids") or []:
            subject_id = _text(subject_id)
            if subject_id in ctx.confirmed_set:
                selected.add(subject_id)
    base_full_list = topic == "base" and any(
        _queried_coverage(ctx.coverage_for(subject_id, product_id))
        or any(
            _text(record.get("product_id")) == product_id
            for record in ctx.evidence_by_subject.get(subject_id, [])
        )
        for subject_id in ctx.confirmed_ids
    )
    if selected:
        # A explicitly confirmed selection is the applicable scope.  A failed,
        # empty-page or not-yet-queried subject remains in A; only a confirmed
        # ``not_applicable`` coverage record removes it.
        scope = set(selected)
    elif base_full_list:
        # The three base products are the full-roster base plan.  A missing
        # page/error for one subject does not shrink A; it lowers K.
        scope = set(ctx.confirmed_ids)
    else:
        # An unselected optional supplement/product never expands to the whole
        # roster.
        scope = {
            subject_id
            for subject_id in ctx.confirmed_ids
            if _queried_coverage(ctx.coverage_for(subject_id, product_id))
            or any(
                _text(record.get("product_id")) == product_id
                for record in ctx.evidence_by_subject.get(subject_id, [])
            )
        }
    eligible: set[str] = set()
    conclusive: set[str] = set()
    hit: set[str] = set()
    for subject_id in scope:
        evidence = [
            record
            for record in ctx.evidence_by_subject.get(subject_id, [])
            if _text(record.get("product_id")) == product_id
        ]
        coverage = ctx.coverage_for(subject_id, product_id)
        coverage_state = _text((coverage or {}).get("state"))
        coverage_eligible = bool((coverage or {}).get("denominator_eligible"))
        if coverage_state != "not_applicable":
            eligible.add(subject_id)
        # K is the number of subjects with a conclusive judgement for this
        # product.  covered-but-undisclosed, error and not_queried are not K.
        if any(_ev_status(record) in {"observed", "zero"} for record in evidence):
            conclusive.add(subject_id)
        elif coverage_state == "empty" and coverage_eligible:
            conclusive.add(subject_id)
        # H is a distinct-subject count of positive/observed facts.  It can
        # never exceed K; record counts are reported in a separate row.
        if any(_is_positive_hit(record) for record in evidence):
            hit.add(subject_id)
    return scope, eligible, conclusive, hit


def _build_topics(ctx: _Context) -> None:
    product_ids: list[str] = []
    for selection in ctx.selections:
        for product_id in selection.get("product_ids") or []:
            product_id = _text(product_id)
            if product_id in ROUTES and product_id not in product_ids:
                product_ids.append(product_id)
    for product_id in ctx.evidence_by_product:
        if product_id in ROUTES and product_id not in product_ids:
            product_ids.append(product_id)
    for (_, product_id), coverage in sorted(ctx.coverage_by_key.items()):
        if product_id in ROUTES and product_id not in product_ids and _queried_coverage(coverage):
            product_ids.append(product_id)
    product_ids.sort(key=lambda pid: (TOPIC_ORDER.index(_text((ROUTES.get(pid) or {}).get("topic"))) if _text((ROUTES.get(pid) or {}).get("topic")) in TOPIC_ORDER else 99, PRODUCT_NAME_BY_ID.get(pid, pid)))

    N = len(ctx.confirmed_ids)
    if N == 0:
        return
    selected_topics = {_text(item.get("topic")) for item in ctx.selections if _text(item.get("topic"))}

    for product_id in product_ids:
        route = ROUTES.get(product_id) or {}
        topic = _text(route.get("topic"))
        product_name = _text(route.get("name")) or product_id
        scope, eligible, conclusive, hit = _product_scope(ctx, product_id)
        A = len(eligible)
        K = len(conclusive)
        H = len(hit)
        scope_count = len(scope)
        product_evidence = ctx.evidence_by_product.get(product_id, [])
        product_period = _product_period_label(ctx, product_id, product_evidence)
        coverage_ids, coverage_truncated = _cap_ids(
            (
                _ev_id(record)
                for subject_id in scope
                for record in ctx.evidence_by_subject.get(subject_id, [])
                if _text(record.get("product_id")) == product_id
            ),
            60,
        )
        # Product-level coverage summary.  None means "not queried / no
        # conclusive subject"; it is different from a real zero hit.
        if A == 0:
            value = None
            k_value = None
            h_value = None
            note = (
                f"确认范围 {scope_count} 家；没有可纳入的覆盖/证据主体，不计算比例。"
                "未查询、未取得页面或错误不能当作查询无结果。"
            )
        else:
            value = K
            k_value = K
            h_value = H if K else None
            note = (
                f"确认范围 {scope_count} 家；A={A} 家已纳入本产品，K={K} 家可判断，H={H} 家有正/已观测记录。"
                "覆盖为已取得证据的覆盖，不是全市场覆盖率。"
            )
        if product_period.startswith("混合口径"):
            note += " 本产品同时包含无业务年份的快照/累计字段和带年份字段，coverage 标签为混合口径；具体数字按各指标自身期间读取。"
        ctx.topic_rows.append(
            {
                "row_kind": "summary",
                "cohort_key": "",
                "topic": topic,
                "subject_id": "",
                "product_id": product_id,
                "product_name": product_name,
                "metric": "专题覆盖",
                "value": value,
                "unit": "家可判断" if value is not None else "",
                "period": product_period,
                "N": N,
                "A": A,
                "K": k_value,
                "H": h_value,
                "unknown_count": A - (k_value or 0),
                "rate_known": round(h_value / k_value, 6) if h_value is not None and k_value else None,
                "rate_all": round(h_value / N, 6) if h_value is not None and N else None,
                "denominator": "A=已纳入且适用；K=可判断；H=有正/已观测记录",
                "source_field": "snapshot:evidence; snapshot:coverage",
                "evidence_ids": coverage_ids,
                "evidence_ids_truncated": coverage_truncated,
                "note": note,
                "scope_subject_count": scope_count,
                "selected_topic": topic in selected_topics,
            }
        )
        records_by_subject = {
            subject_id: _record_count(
                [
                    record
                    for record in ctx.evidence_by_subject.get(subject_id, [])
                    if _text(record.get("product_id")) == product_id
                ]
            )
            for subject_id in eligible
        }
        total_records = sum(records_by_subject.values())
        record_hits = sum(1 for value_records in records_by_subject.values() if value_records > 0)
        if K == 0:
            record_value = None
            record_h = None
        else:
            record_value = total_records
            record_h = record_hits if K else None
        ctx.topic_rows.append(
            {
                "row_kind": "summary",
                "cohort_key": "",
                "topic": topic,
                "subject_id": "",
                "product_id": product_id,
                "product_name": product_name,
                "metric": "记录条数",
                "value": record_value,
                "unit": "条" if record_value is not None else "",
                "period": product_period,
                "N": N,
                "A": A,
                "K": K if K else None,
                "H": record_h,
                "unknown_count": A - (K or 0),
                "rate_known": round(record_h / K, 6) if record_h is not None and K else None,
                "rate_all": round(record_h / N, 6) if record_h is not None and N else None,
                "denominator": "每条记录按来源主键去重；记录数不是客户数",
                "source_field": "source_record_id",
                "evidence_ids": coverage_ids,
                "evidence_ids_truncated": coverage_truncated,
                "note": (
                    "记录条数按主体分别归并后再汇总；记录数不是客户数；该行期间为产品级混合口径。"
                    if product_period.startswith("混合口径")
                    else "记录条数按主体分别归并后再汇总；记录数不是客户数。"
                ),
                "scope_subject_count": scope_count,
                "selected_topic": topic in selected_topics,
            }
        )

        # Curated business metrics for this product.
        specs = PRODUCT_SPECS.get(product_name, [])
        for spec in specs:
            observations_by_subject: dict[str, list[dict[str, Any]]] = {}
            for subject_id in eligible:
                observations = _subject_observations(ctx, subject_id, product_id, spec)
                if observations:
                    observations_by_subject[subject_id] = observations
            if not observations_by_subject:
                continue
            rows = _summary_metric_rows(
                ctx,
                product_id=product_id,
                spec=spec,
                observations_by_subject=observations_by_subject,
                scope_ids=sorted(scope),
                eligible_ids=sorted(eligible),
                conclusive_ids=sorted(conclusive),
                N=N,
            )
            ctx.topic_rows.extend(rows)

            # Enterprise-level details: actual values and source pointers.
            for subject_id in sorted(eligible):
                observations = observations_by_subject.get(subject_id) or []
                if not observations:
                    continue
                profile = ctx.profile_by_id.get(subject_id) or {}
                cohort_key = (
                    (profile.get("user_groups") or [profile.get("rule_group") or ""])[0]
                    if (profile.get("user_groups") or profile.get("rule_group"))
                    else ""
                )
                for item in observations:
                    numeric = _num(item.get("numeric"))
                    value = item.get("value")
                    unit = _text(item.get("unit"))
                    labels = item.get("labels") or []
                    if _is_missing(value) and numeric is None:
                        continue
                    ctx.topic_rows.append(
                        {
                            "row_kind": "subject",
                            "cohort_key": cohort_key,
                            "topic": topic,
                            "subject_id": subject_id,
                            "enterprise_name": ctx.subject_name(subject_id),
                            "product_id": product_id,
                            "product_name": product_name,
                            "metric": str(spec.get("label") or spec.get("key") or "指标")
                            + (f"·{item.get('sub_label')}" if item.get("sub_label") else ""),
                            "value": value,
                            "unit": unit,
                            "period": item.get("period") or product_period,
                            "N": 1,
                            "A": 1,
                            "K": 1,
                            "H": 1 if numeric != 0 and not _is_missing(value) else 0,
                            "denominator": "该主体该指标；1=有该值",
                            "source_field": item.get("source_field") or "",
                            "evidence_ids": item.get("evidence_ids") or [],
                            "evidence_ids_truncated": False,
                            "note": (
                                "企业级明细；来源字段与证据 ID 同行保留。"
                                + (" 多标签逐值展平。" if len(labels) > 1 else "")
                            ),
                        }
                    )

        # Actual cohort × topic intersection.  Only the coverage row is
        # repeated per cohort so the table stays readable.
        for cohort in ctx.cohorts:
            members = set(cohort.get("subject_ids") or [])
            if not members:
                continue
            in_scope = scope & members
            if not in_scope:
                continue
            eligible_c = eligible & members
            conclusive_c = conclusive & members
            hit_c = hit & members
            A_c = len(eligible_c)
            K_c = len(conclusive_c)
            H_c = len(hit_c)
            if A_c == 0:
                value_c: Any = None
                k_value_c: int | None = None
                h_value_c: int | None = None
                note_c = f"该客群在确认范围 {len(in_scope)} 家，但没有纳入本产品的覆盖/证据主体；不计算比例。"
            else:
                value_c = K_c
                k_value_c = K_c
                h_value_c = H_c if K_c else None
                note_c = (
                    f"客群内确认范围 {len(in_scope)} 家，A={A_c} 家已纳入，K={K_c} 家可判断，H={H_c} 家有正/已观测记录。"
                )
            ctx.topic_rows.append(
                {
                    "row_kind": "summary",
                    "cohort_key": cohort["cohort_key"],
                    "topic": topic,
                    "subject_id": "",
                    "product_id": product_id,
                    "product_name": product_name,
                    "metric": "客群专题覆盖",
                    "value": value_c,
                    "unit": "家可判断" if value_c is not None else "",
                    "period": product_period,
                    "N": len(members),
                    "A": A_c,
                    "K": k_value_c,
                    "H": h_value_c,
                    "unknown_count": A_c - (k_value_c or 0),
                    "rate_known": round(h_value_c / k_value_c, 6) if h_value_c is not None and k_value_c else None,
                    "rate_all": round(h_value_c / len(members), 6) if h_value_c is not None and members else None,
                    "denominator": "N=该客群成员；A=成员中已纳入该产品；K=可判断；H=命中",
                    "source_field": "snapshot:evidence; snapshot:coverage",
                    "evidence_ids": coverage_ids,
                    "evidence_ids_truncated": coverage_truncated,
                    "note": note_c,
                    "scope_subject_count": len(in_scope),
                    "selected_topic": topic in selected_topics,
                }
            )

    # Confirmed selections whose products were not in the read views still
    # need an honest gap row rather than disappearing.
    for selection in ctx.selections:
        topic = _text(selection.get("topic"))
        if topic not in DEEP_TOPICS:
            continue
        selected_subjects = [
            _text(sid)
            for sid in selection.get("subject_ids") or []
            if _text(sid) in ctx.confirmed_set
        ]
        for product_id in selection.get("product_ids") or []:
            product_id = _text(product_id)
            if product_id not in ROUTES:
                continue
            if any(row.get("product_id") == product_id for row in ctx.topic_rows):
                continue
            ctx.topic_rows.append(
                {
                    "row_kind": "summary",
                    "cohort_key": _text(selection.get("cohort_key")),
                    "topic": topic,
                    "subject_id": "",
                    "product_id": product_id,
                    "product_name": PRODUCT_NAME_BY_ID.get(product_id, product_id),
                    "metric": "专题覆盖",
                    "value": None,
                    "unit": "",
                    "period": ctx.period_label,
                    "N": len(ctx.confirmed_ids),
                    "A": 0,
                    "K": None,
                    "H": None,
                    "unknown_count": 0,
                    "rate_known": None,
                    "rate_all": None,
                    "denominator": "A=0：未取得覆盖或证据，不计算比例",
                    "source_field": "snapshot:coverage",
                    "evidence_ids": [],
                    "note": f"确认范围 {len(selected_subjects)} 家，但本产品没有覆盖/证据记录；未执行或未取得页面，不能当作零结果。",
                    "scope_subject_count": len(selected_subjects),
                    "selected_topic": True,
                }
            )


# ---------------------------------------------------------------------------
# Recommendations, insights and report assembly
# ---------------------------------------------------------------------------


def _top_distribution(ctx: _Context, dimension: str) -> dict[str, Any] | None:
    rows = [
        row
        for row in ctx.distributions
        if row.get("dimension") == dimension and row.get("H") is not None and int(row.get("H") or 0) > 0
    ]
    if not rows:
        return None
    return sorted(rows, key=lambda row: (-int(row.get("H") or 0), str(row.get("value"))))[0]


def _distribution_evidence_ids(ctx: _Context, dimension: str, value: str) -> list[str]:
    fields = DIMENSION_SOURCES.get(dimension, [])
    ids: list[str] = []
    for subject_id in ctx.confirmed_ids:
        if value not in _cross_values(ctx, subject_id, dimension):
            continue
        for record in ctx.evidence_by_subject.get(subject_id, []):
            if fields and not _field_in_source(_text(record.get("source_field")), fields):
                continue
            ids.append(_ev_id(record))
    capped, _truncated = _cap_ids(ids, 40)
    return capped


def _json_rate(value: Any) -> str:
    number = _num(value)
    if number is None:
        return "未披露"
    return f"{number * 100:.1f}%"


def _coverage_sentence(ctx: _Context) -> str:
    outcomes = Counter(mapping.get("outcome") for mapping in ctx.mappings)
    unresolved = outcomes.get("ambiguous", 0) + outcomes.get("unmatched", 0) + outcomes.get("not_queried", 0)
    excluded = outcomes.get("excluded", 0)
    return (
        f"原名单 {len(ctx.rows)} 行，确认 {len(ctx.confirmed_ids)} 家独立主体；"
        f"重复映射 {outcomes.get('duplicate_row', 0)} 行，未解决/未查 {unresolved} 行，排除 {excluded} 行。"
        f"证据 {len(ctx.evidence)} 条、覆盖记录 {len(ctx.coverage)} 条，资料时点 {ctx.as_of}。"
    )


def _distribution_counts_phrase(
    ctx: _Context, dimension: str, label: str, *, max_items: int = 4
) -> str:
    """List actual counts instead of calling the first sorted value dominant."""
    rows = [
        row
        for row in ctx.distributions
        if row.get("dimension") == dimension and row.get("H") is not None and int(row.get("H") or 0) > 0
    ]
    if not rows:
        return f"{label}：无法判断"
    rows.sort(key=lambda row: (-int(row.get("H") or 0), str(row.get("value"))))
    shown = rows[:max_items]
    parts = [
        f"{row.get('value')} {row.get('H')}/{row.get('K')}"
        for row in shown
    ]
    remaining = len(rows) - len(shown)
    if remaining > 0:
        parts.append(f"另有 {remaining} 类")
    unknown = next(
        (
            row
            for row in ctx.distributions
            if row.get("dimension") == dimension and row.get("value") == "未知"
        ),
        None,
    )
    suffix = f"；未知 {unknown.get('unknown_count')} 家" if unknown and unknown.get("unknown_count") else ""
    return f"{label}：" + "、".join(parts) + suffix


def _base_structure_sentence(ctx: _Context) -> str:
    bits = [
        _distribution_counts_phrase(ctx, "industry_l2", "二级行业"),
        _distribution_counts_phrase(ctx, "size", "规模"),
        _distribution_counts_phrase(ctx, "province", "注册省份"),
    ]
    if all("无法判断" in bit for bit in bits):
        return "基础字段不足，暂不能判断行业、规模或注册地域结构。"
    return "；".join(bits) + f"；分母为 {len(ctx.confirmed_ids)} 家已确认主体。"


def _topic_coverage_rows(ctx: _Context) -> list[dict[str, Any]]:
    return [
        row
        for row in ctx.topic_rows
        if row.get("row_kind") == "summary"
        and row.get("cohort_key") == ""
        and row.get("metric") == "专题覆盖"
        and row.get("selected_topic") and row.get("topic") in DEEP_TOPICS
    ]


def _topics_with_evidence(ctx: _Context) -> set[str]:
    return {_text(row["topic"]) for row in _topic_coverage_rows(ctx) if int(row.get("K") or 0) > 0}


def _build_insights(ctx: _Context) -> None:
    N = len(ctx.confirmed_ids)
    selected_topics = sorted({_text(item.get("topic")) for item in ctx.selections if _text(item.get("topic"))})
    outcomes = Counter(mapping.get("outcome") for mapping in ctx.mappings)

    # 1) Roster and evidence coverage is always useful, even when empty.
    coverage_evidence = _cap_ids(
        (
            _ev_id(record)
            for subject_id in ctx.confirmed_ids
            for record in ctx.evidence_by_subject.get(subject_id, [])
            if _text(record.get("topic")) in BASE_TOPICS
        ),
        30,
    )[0]
    ctx.insights.append(
        {
            "title": "名单对账与证据覆盖",
            "finding": _coverage_sentence(ctx),
            "interpretation": (
                f"后续所有比例的分母是 {N} 家已确认独立主体；原名单行数不是企业数。"
                "未解决行不进入专题分母，重复行共享主体。"
            ),
            "cohort_key": "",
            "claim_type": "observed" if N else "rule",
            "evidence_ids": coverage_evidence,
            "counterexample": "",
            "limitation": (
                "重复行只说明同一主体被多次列出；未匹配/歧义行不能当作不存在的企业。"
                if N
                else "未取得可核实主体时，不生成结构、客群或专题结论。"
            ),
        }
    )

    if not N:
        if ctx.selections:
            ctx.insights.append(
                {
                    "title": "已确认专题尚未形成证据",
                    "finding": f"确认单包含 {len(selected_topics)} 个专题，但没有已确认主体/证据可供计算。",
                    "interpretation": "先完成主体确权与基础取数，再按确认范围执行专题；不把未执行写成零结果。",
                    "cohort_key": "",
                    "claim_type": "rule",
                    "evidence_ids": [],
                    "counterexample": "",
                    "limitation": "试运行或主体未解决阶段不生成画像、客群或商业建议。",
                }
            )
        return

    # 2) Base structure.
    industry = _top_distribution(ctx, "industry_l2")
    size = _top_distribution(ctx, "size")
    province = _top_distribution(ctx, "province")
    struct_evidence: list[str] = []
    if industry:
        struct_evidence.extend(_distribution_evidence_ids(ctx, "industry_l2", str(industry.get("value"))))
    if size:
        struct_evidence.extend(_distribution_evidence_ids(ctx, "size", str(size.get("value"))))
    if province:
        struct_evidence.extend(_distribution_evidence_ids(ctx, "province", str(province.get("value"))))
    struct_evidence = _cap_ids(struct_evidence, 40)[0]
    ctx.insights.append(
        {
            "title": "基础结构与并列计数",
            "finding": _base_structure_sentence(ctx),
            "interpretation": (
                f"对“{ctx.business or '本次业务'}”而言，可先用这些结构分层选择同场景案例和访谈对象；"
                "这是本名单内结构，不表示市场份额或行业整体。"
            ),
            "cohort_key": "",
            "claim_type": "observed",
            "evidence_ids": struct_evidence,
            "counterexample": "",
            "limitation": "注册地不等于办公地/销售地；规模为当前快照；未知量单列，未按 0 计入。",
        }
    )

    # 3) Keywords and cross-industry common themes.
    keyword_row = _top_distribution(ctx, "keywords")
    if keyword_row:
        keyword = str(keyword_row.get("value"))
        holders = [
            sid for sid in ctx.confirmed_ids if keyword in _cross_values(ctx, sid, "keywords")
        ]
        industries = {
            _text((ctx.profile_by_id.get(sid) or {}).get("industry_l1"))
            for sid in holders
            if _text((ctx.profile_by_id.get(sid) or {}).get("industry_l1"))
        }
        ctx.insights.append(
            {
                "title": f"业务关键词“{keyword}”的覆盖",
                "finding": (
                    f"“{keyword}”覆盖 {keyword_row.get('H')}/{keyword_row.get('K')} 个可判断主体"
                    f"（占全部 {N} 家的 {_json_rate(keyword_row.get('rate_all'))}），"
                    f"分布在 {len(industries)} 个行业门类。"
                ),
                "interpretation": (
                    f"该词可作为与“{ctx.business or '本次业务'}”交流时的共同主题线索；"
                    "标签/描述共现不等于采购需求，也不能证明交易或收入。"
                ),
                "cohort_key": "",
                "claim_type": "rule",
                "evidence_ids": _distribution_evidence_ids(ctx, "keywords", keyword),
                "counterexample": (
                    "同名单中存在该关键词但未进入相关客群的企业；关键词不是客户资格。"
                    if len(holders) < N
                    else ""
                ),
                "limitation": (
                    "多标签逐值计企业数；合计可大于 N；企业名称不参与关键词匹配。"
                    + (
                        " 部分主体的业务标签/产品词表被截断，只保留可单独解析的完整项；"
                        "这是不完整词表，不足以判断“无相关标签”。"
                        if any(profile.get("keywords_truncated") for profile in ctx.profile_by_id.values())
                        else ""
                    )
                ),
            }
        )

    # 4) Top rule/user cohorts.
    cohort_insights = 0
    for cohort in sorted(
        ctx.cohorts,
        key=lambda item: (0 if item.get("source") == "user_group" else 1, -int(item.get("N") or 0)),
    ):
        if cohort_insights >= 3:
            break
        members = cohort.get("subject_ids") or []
        if not members:
            continue
        differences = cohort.get("differences") or []
        counterexamples = cohort.get("counterexamples") or []
        counterexample_text = ""
        if counterexamples:
            counterexample_text = "；".join(
                f"{item.get('enterprise_name') or item.get('subject_id')}：{item.get('why') or item.get('reason') or ''}"
                for item in counterexamples[:2]
            )
        finding = f"{cohort.get('title')}共 {len(members)} 家；规则：{cohort.get('rule')}."
        if differences:
            finding += " 与其余主体最不同的是：" + differences[0] + "。"
        else:
            finding += " 暂未发现相对其余主体足够强的结构差异，不能据此命名成一个有区别的客群。"
        interpretation = (
            f"可作为“{ctx.business or '本次业务'}”下一轮案例交流或访谈的候选群体；"
            "命名的依据是规则与名单内统计，不是购买意向或成交概率。"
        )
        if cohort.get("questions"):
            interpretation += " 建议先核实：" + cohort["questions"][0]
        ctx.insights.append(
            {
                "title": f"客群：{cohort.get('title')}",
                "finding": finding,
                "interpretation": interpretation,
                "cohort_key": cohort.get("cohort_key"),
                "claim_type": "user_input" if cohort.get("source") == "user_group" else "rule",
                "evidence_ids": cohort.get("evidence_ids") or [],
                "counterexample": counterexample_text,
                "limitation": (
                    "用户分组的含义由用户提供，报告不改写；规则分群可一企多群；"
                    "缺失记录不等于没有该事实。"
                ),
            }
        )
        cohort_insights += 1

    # 5) Confirmed topics and observed deep topics.
    topic_insight_count = 0
    topic_groups: dict[str, list[dict[str, Any]]] = {}
    for candidate in _topic_coverage_rows(ctx):
        candidate_topic = _text(candidate.get("topic"))
        topic_groups.setdefault(candidate_topic, []).append(candidate)
    for topic, candidates in topic_groups.items():
        # Choose the product that actually has the most judgement, not simply
        # the first product in catalogue order (a zero-coverage companion row
        # must not hide the observed product).
        row = sorted(
            candidates,
            key=lambda item: (
                1 if int(item.get("A") or 0) > 0 else 0,
                int(item.get("K") or 0) if item.get("K") is not None else -1,
                int(item.get("H") or 0) if item.get("H") is not None else -1,
                int(item.get("A") or 0),
                str(item.get("product_name")),
            ),
            reverse=True,
        )[0]
        A = int(row.get("A") or 0)
        K = int(row.get("K") or 0) if row.get("K") is not None else 0
        H = int(row.get("H") or 0) if row.get("H") is not None else 0
        product_name = _text(row.get("product_name"))
        if K == 0:
            ctx.insights.append(
                {
                    "title": f"专题缺口：{TOPIC_LABELS.get(topic, topic)}",
                    "finding": (
                        f"{product_name} 的确认范围有 {row.get('scope_subject_count') or 0} 家，"
                        f"其中适用 {A} 家、可判断 0 家；没有可计算的命中比例。"
                    ),
                    "interpretation": "先确认是否执行该产品、是否取到页面，再决定下一步；不把未执行写成零结果。",
                    "cohort_key": row.get("cohort_key") or "",
                    "claim_type": "rule",
                    "evidence_ids": row.get("evidence_ids") or [],
                    "counterexample": "",
                    "limitation": "未查、未返回、错误与真实零分开；本行不构成对客户的否定结论。",
                }
            )
            topic_insight_count += 1
            continue
        spec_rows = [
            candidate
            for candidate in ctx.topic_rows
            if candidate.get("row_kind") == "summary"
            and candidate.get("cohort_key") == ""
            and candidate.get("topic") == topic
            and candidate.get("metric") not in {"专题覆盖", "记录条数"}
            and candidate.get("value") is not None
            and candidate.get("H") is not None
        ]
        metric_text = ""
        if spec_rows:
            spec = sorted(
                spec_rows,
                key=lambda candidate: (-(int(candidate.get("H") or 0)), str(candidate.get("metric"))),
            )[0]
            metric_text = (
                f" 代表指标“{spec.get('metric')}”={spec.get('value')}"
                f"{(' ' + str(spec.get('unit'))) if spec.get('unit') else ''}"
                f"（H={spec.get('H')}/K={spec.get('K')}）。"
            )
        topic_evidence = _cap_ids(
            (
                _ev_id(record)
                for subject_id in ctx.confirmed_ids
                for record in ctx.evidence_by_subject.get(subject_id, [])
                if _text(record.get("product_id")) == _text(row.get("product_id"))
            ),
            40,
        )[0]
        ctx.insights.append(
            {
                "title": f"专题发现：{TOPIC_LABELS.get(topic, topic)}",
                "finding": (
                    f"{product_name}：A={A} 家已纳入，K={K} 家可判断，H={H} 家有正/已观测记录。"
                    + metric_text
                ),
                "interpretation": (
                    f"这些记录只能回答“{ctx.business or '本次业务'}”相关的历史资料问题；"
                    "不能用它判断当前采购意向、成交概率或全市场覆盖率。"
                ),
                "cohort_key": row.get("cohort_key") or "",
                "claim_type": "observed",
                "evidence_ids": topic_evidence or row.get("evidence_ids") or [],
                "counterexample": "",
                "limitation": (
                    "公开记录覆盖有限；快照不是全量历史；缺报/未披露不按零处理；"
                    "同一企业多类明细不能相乘。"
                ),
            }
        )
        topic_insight_count += 1
        if topic_insight_count >= 4:
            break

    for topic in selected_topics:
        if topic in topic_groups or topic in BASE_TOPICS:
            continue
        ctx.insights.append(
            {
                "title": f"已确认但未取得证据：{TOPIC_LABELS.get(topic, topic)}",
                "finding": f"确认单选择了 {TOPIC_LABELS.get(topic, topic)}，但没有该专题的已取得证据。",
                "interpretation": "保留为缺口，不生成结论；需要时按确认单范围执行后再补。",
                "cohort_key": "",
                "claim_type": "rule",
                "evidence_ids": [],
                "counterexample": "",
                "limitation": "未执行/未返回不是零命中。",
            }
        )

    # 6) Explicit gaps and limits.
    gaps: list[str] = []
    if ctx.mode == "dry-run":
        gaps.append("本次为试运行（dry-run），未向数据源提交名单或专题查询")
    unresolved = outcomes.get("ambiguous", 0) + outcomes.get("unmatched", 0) + outcomes.get("not_queried", 0)
    if unresolved:
        gaps.append(f"{unresolved} 行未解决/未查询，未进入客群与专题分母")
    known_industry = sum(1 for profile in ctx.profile_by_id.values() if profile.get("industry_l2") or profile.get("industry_l1"))
    known_size = sum(1 for profile in ctx.profile_by_id.values() if profile.get("size"))
    known_region = sum(1 for profile in ctx.profile_by_id.values() if profile.get("province"))
    known_keywords = sum(1 for profile in ctx.profile_by_id.values() if profile.get("keywords"))
    if known_industry < N:
        gaps.append(f"行业可判断 {known_industry}/{N}")
    if known_size < N:
        gaps.append(f"规模可判断 {known_size}/{N}")
    if known_region < N:
        gaps.append(f"注册省份可判断 {known_region}/{N}")
    if known_keywords < N:
        gaps.append(f"业务关键词可判断 {known_keywords}/{N}")
    not_queried = sum(1 for record in ctx.coverage if _text(record.get("state")) in {"not_queried", "error"})
    if not_queried:
        gaps.append(f"{not_queried} 条产品覆盖为未查询或错误")
    truncated = sum(1 for record in ctx.evidence if _ev_status(record) == "truncated")
    if truncated:
        gaps.append(f"{truncated} 条证据被截断")
    if not ctx.complete:
        gaps.append("运行元数据标记为部分覆盖/未完成")
    if gaps:
        ctx.insights.append(
            {
                "title": "覆盖缺口与使用边界",
                "finding": "；".join(gaps) + "。",
                "interpretation": (
                    "缺口不能用推断填满；报告中所有比例都能回到 N/A/K/H 和证据状态。"
                    "若要把某群用于业务动作，请先补齐对应访谈或核实。"
                ),
                "cohort_key": "",
                "claim_type": "rule",
                "evidence_ids": [],
                "counterexample": "",
                "limitation": "本报告不寻找名单外潜客，不预测成交概率，不把历史资料写成实时商机。",
            }
        )


def _executive_summary(ctx: _Context) -> list[str]:
    N = len(ctx.confirmed_ids)
    lines: list[str] = []
    outcomes = Counter(mapping.get("outcome") for mapping in ctx.mappings)
    if ctx.mode == "dry-run":
        lines.append("本次为试运行：只保存名单、业务范围和口径，未向数据源发起主体或专题查询。")
    lines.append(
        f"原名单 {len(ctx.rows)} 行，去重后 {N} 家已确认主体；重复映射 "
        f"{outcomes.get('duplicate_row', 0)} 行，未解决/未查 "
        f"{outcomes.get('ambiguous', 0) + outcomes.get('unmatched', 0) + outcomes.get('not_queried', 0)} 行。"
    )
    if N:
        lines.append(_base_structure_sentence(ctx))
    if ctx.cohorts:
        user_count = sum(1 for cohort in ctx.cohorts if cohort.get("source") == "user_group")
        rule_count = len(ctx.cohorts) - user_count
        top_n = max(int(cohort.get("N") or 0) for cohort in ctx.cohorts)
        top_titles = [
            f"“{cohort.get('title')}” {cohort.get('N')} 家"
            for cohort in ctx.cohorts
            if int(cohort.get("N") or 0) == top_n
        ]
        lines.append(
            f"形成 {len(ctx.cohorts)} 个可解释群体（用户分组 {user_count} 个、规则分群 {rule_count} 个）；"
            f"成员数最多的是{'、'.join(top_titles)}"
            + ("（并列）。" if len(top_titles) > 1 else "。")
        )
    topic_rows = _topic_coverage_rows(ctx)
    if topic_rows:
        observed = [row for row in topic_rows if int(row.get("K") or 0) > 0]
        if observed:
            best = max(
                observed,
                key=lambda row: (
                    int(row.get("K") or 0) if row.get("K") is not None else -1,
                    int(row.get("H") or 0) if row.get("H") is not None else -1,
                    int(row.get("A") or 0),
                ),
            )
            lines.append(
                f"专题 {TOPIC_LABELS.get(_text(best.get('topic')), _text(best.get('topic')))} 覆盖 "
                f"A={best.get('A')}、K={best.get('K') if best.get('K') is not None else 0}、"
                f"H={best.get('H') if best.get('H') is not None else 0}；"
                "所有专题结论仅描述已取得记录。"
            )
        else:
            lines.append("已确认专题没有可用覆盖/证据，未计算专题比例。")
    else:
        lines.append("本次只做基础概览，未执行专题深查，也没有模型结果。")
    lines.append("局限：没有市场基准；注册/办公/销售/项目地分开；快照不等于历史趋势；不预测成交。")
    return lines[:6]


def _abstract(ctx: _Context) -> str:
    N = len(ctx.confirmed_ids)
    business = ctx.business or "未提供具体业务线"
    list_label = "存量客户名单"
    if ctx.mode == "dry-run":
        return (
            f"本次以“{business}”为分析业务，对{list_label}做试运行：只保存名单与口径，"
            "未向数据源查询主体或专题，因此不生成企业画像、客群和推荐。"
            "后续需确认业务范围并显式执行。"
        )
    if not N:
        return (
            f"本报告以“{business}”为分析业务，读取原名单 {len(ctx.rows)} 行，"
            f"但没有获得可核实的已确认主体（证据 {len(ctx.evidence)} 条、覆盖 {len(ctx.coverage)} 条）。"
            "报告只保留映射与缺口，不用空数据拼造画像。"
        )
    bits = [f"确认 {N} 家独立主体（原名单 {len(ctx.rows)} 行），资料截至 {ctx.as_of}"]
    for dimension, label in (("industry_l2", "二级行业"), ("size", "规模"), ("province", "注册省份")):
        phrase = _distribution_counts_phrase(ctx, dimension, label, max_items=2)
        if "无法判断" not in phrase:
            bits.append(phrase)
    tail = (
        f"已确认专题 {len({_text(item.get('topic')) for item in ctx.selections if _text(item.get('topic'))})} 个。"
        if ctx.selections
        else "本次仅做基础画像，未执行专题深查。"
    )
    return "；".join(bits) + "。" + tail + "所有比例均受 N/A/K/H 和证据覆盖限制。"


def _summary(ctx: _Context) -> str:
    N = len(ctx.confirmed_ids)
    if ctx.mode == "dry-run":
        return (
            "本次为试运行。名单、业务线、分析目标与统计口径已冻结，但没有主体核实、基础画像或专题证据，"
            "所以报告不显示企业数量、客群、专题命中或推荐。试运行不等于查询无结果。"
        )
    if not N:
        return (
            f"原名单共 {len(ctx.rows)} 行，但没有可核实的独立主体。"
            "报告保留每一行的去向、未解决原因和证据覆盖缺口；没有足够主体时不生成分布、客群或商业建议。"
        )
    parts = [
        _coverage_sentence(ctx),
        _base_structure_sentence(ctx),
    ]
    if ctx.cohorts:
        user_count = sum(1 for cohort in ctx.cohorts if cohort.get("source") == "user_group")
        parts.append(
            f"形成 {len(ctx.cohorts)} 个可解释群体，其中用户分组 {user_count} 个、规则分群 {len(ctx.cohorts) - user_count} 个；"
            "成员可重叠，规则分群不覆盖用户分组。"
        )
    else:
        parts.append("当前没有足够可解释的成员组合形成自动客群；不强行命名。")
    if ctx.selections:
        parts.append(
            "专题统计只使用确认范围与已取得快照；未查、缺报、未披露、真实零和截断分别保留，"
            "历史记录不写成当前采购意向。"
        )
    else:
        parts.append("未执行专题深查，因此没有专题命中、模型验证或逐企估值。")
    return " ".join(parts)



def _overview_metrics(ctx: _Context) -> list[dict[str, Any]]:
    N = len(ctx.confirmed_ids)
    outcomes = Counter(mapping.get("outcome") for mapping in ctx.mappings)

    def known(predicate: Any) -> int:
        return sum(1 for profile in ctx.profile_by_id.values() if predicate(profile))

    def original_size_text(profile: Mapping[str, Any]) -> str:
        sources = profile.get("source_values")
        if isinstance(sources, Mapping) and "size" in sources:
            return _text(sources.get("size"))
        return _text(profile.get("size"))

    rows = [
        {
            "label": "原名单行",
            "value": len(ctx.rows),
            "unit": "行",
            "note": "每行仅一个去向",
            "denominator": "",
        },
        {
            "label": "已确认独立主体",
            "value": N,
            "unit": "家",
            "note": "按主体去重，不是名单行数",
            "denominator": "N",
        },
        {
            "label": "重复映射行",
            "value": outcomes.get("duplicate_row", 0),
            "unit": "行",
            "note": "共享同一主体，不重复计入 N",
            "denominator": "",
        },
        {
            "label": "未解决/未查行",
            "value": outcomes.get("ambiguous", 0) + outcomes.get("unmatched", 0) + outcomes.get("not_queried", 0),
            "unit": "行",
            "note": "歧义、未匹配或未查询",
            "denominator": "",
        },
        {
            "label": "行业大类可判断",
            "value": known(lambda profile: bool(_text(profile.get("industry_l2")))),
            "unit": "家",
            "note": "注册国标行业大类",
            "denominator": f"N={N}",
        },
        {
            "label": "法定形式可判断",
            "value": known(lambda profile: bool(_text(profile.get("legal_form")))),
            "unit": "家",
            "note": "由注册企业类型归并；不推断控股关系",
            "denominator": f"N={N}",
        },
        {
            "label": "企业类型明细可判断",
            "value": known(lambda profile: bool(_text(profile.get("enterprise_type")))),
            "unit": "家",
            "note": "注册子类明细，与法定形式分列",
            "denominator": f"N={N}",
        },
        {
            "label": "经营状态可判断",
            "value": known(lambda profile: bool(_text(profile.get("oper_status")))),
            "unit": "家",
            "note": "当前登记快照",
            "denominator": f"N={N}",
        },
        {
            "label": "规模原始文本",
            "value": known(lambda profile: bool(original_size_text(profile))),
            "unit": "家",
            "note": "可能为档位或员工人数区间",
            "denominator": f"N={N}",
        },
        {
            "label": "规模档位可判断",
            "value": known(lambda profile: bool(_text(profile.get("size")))),
            "unit": "家",
            "note": "仅明确的大/中/小/微",
            "denominator": f"N={N}",
        },
        {
            "label": "员工人数区间可判断",
            "value": known(lambda profile: bool(_text(profile.get("headcount_band")))),
            "unit": "家",
            "note": "来源区间单列，不折算档位",
            "denominator": f"N={N}",
        },
        {
            "label": "业务关键词可判断",
            "value": known(lambda profile: bool(profile.get("keywords"))),
            "unit": "家",
            "note": "至少一个可解析的业务/产品标签；多标签逐值计",
            "denominator": f"N={N}",
        },
        {
            "label": "成立年份可判断",
            "value": known(lambda profile: profile.get("found_year") is not None),
            "unit": "家",
            "note": "含仅年份/月份精度",
            "denominator": f"N={N}",
        },
        {
            "label": "成立年限可判断",
            "value": known(lambda profile: profile.get("age_years") is not None),
            "unit": "家",
            "note": "仅完整成立日期与资料截至日",
            "denominator": f"N={N}",
        },
        {
            "label": "资质标记可判断",
            "value": known(
                lambda profile: any(profile.get(flag_key) is not None for flag_key, _ in QUALIFICATION_FLAGS)
            ),
            "unit": "家",
            "note": "至少一个资质标记有来源明确的是/否",
            "denominator": f"N={N}",
        },
        {
            "label": "注册省份可判断",
            "value": known(lambda profile: bool(_text(profile.get("province")))),
            "unit": "家",
            "note": "注册口径，不是办公或销售地",
            "denominator": f"N={N}",
        },
        {
            "label": "注册城市可判断",
            "value": known(lambda profile: bool(_text(profile.get("city")))),
            "unit": "家",
            "note": "注册口径，不是办公或销售地",
            "denominator": f"N={N}",
        },
        {
            "label": "具体注册区县可判断",
            "value": known(
                lambda profile: bool(_text(profile.get("city"))) and bool(_text(profile.get("district")))
            ),
            "unit": "家",
            "note": "城市与具体区县同时已知；占位区县不计",
            "denominator": f"N={N}",
        },
    ]
    return rows


def _metrics(ctx: _Context) -> list[dict[str, Any]]:
    N = len(ctx.confirmed_ids)
    outcomes = Counter(mapping.get("outcome") for mapping in ctx.mappings)
    selected_topics = {_text(item.get("topic")) for item in ctx.selections if _text(item.get("topic"))}
    observed_topics = _topics_with_evidence(ctx)
    known_size = sum(1 for profile in ctx.profile_by_id.values() if profile.get("size"))
    rows = [
        {
            "label": "原名单行",
            "value": len(ctx.rows),
            "unit": "行",
            "note": "每行仅一个去向",
            "denominator": "",
        },
        {
            "label": "已确认独立主体",
            "value": N,
            "unit": "家",
            "note": "按主体去重，不是名单行数",
            "denominator": "N",
        },
        {
            "label": "重复映射行",
            "value": outcomes.get("duplicate_row", 0),
            "unit": "行",
            "note": "共享同一主体，不重复计入 N",
            "denominator": "",
        },
        {
            "label": "未解决/未查行",
            "value": outcomes.get("ambiguous", 0) + outcomes.get("unmatched", 0) + outcomes.get("not_queried", 0),
            "unit": "行",
            "note": "歧义、未匹配或未查询",
            "denominator": "",
        },
        {
            "label": "规模可判断",
            "value": known_size,
            "unit": "家",
            "note": "企业指标/工商快照口径",
            "denominator": f"N={N}",
        },
        {
            "label": "证据记录",
            "value": len(ctx.evidence),
            "unit": "条",
            "note": "来自已下载 read_page 视图",
            "denominator": "",
        },
        {
            "label": "已确认专题",
            "value": len(selected_topics),
            "unit": "个",
            "note": f"有证据 {len(observed_topics)} 个",
            "denominator": "",
        },
        {
            "label": "有证据专题",
            "value": f"{len(observed_topics)}/{len(selected_topics)}" if selected_topics else "未确认",
            "unit": "个",
            "note": "分子=至少一个产品有可判断主体（K>0）的确认专题；已确认但未查、失败或未披露均不算。",
            "denominator": "已确认专题",
        },
    ]
    return rows


def _product_rows(ctx: _Context) -> list[dict[str, Any]]:
    ids: list[str] = []
    for product_id in ctx.evidence_by_product:
        if product_id and product_id not in ids:
            ids.append(product_id)
    for _, product_id in sorted(ctx.coverage_by_key):
        if product_id and product_id not in ids:
            ids.append(product_id)
    for selection in ctx.selections:
        for product_id in selection.get("product_ids") or []:
            product_id = _text(product_id)
            if product_id in ROUTES and product_id not in ids:
                ids.append(product_id)
    rows: list[dict[str, Any]] = []
    for product_id in ids:
        route = ROUTES.get(product_id) or {}
        evidence = ctx.evidence_by_product.get(product_id, [])
        coverage = [
            record
            for (subject_id, current_id), record in ctx.coverage_by_key.items()
            if current_id == product_id
        ]
        states = Counter(_text(record.get("state")) for record in coverage)
        queried_subjects = {
            _text(record.get("subject_id")) for record in coverage if _queried_coverage(record)
        }
        used = bool(evidence or queried_subjects)
        selected = any(product_id in (_text(pid) for pid in selection.get("product_ids") or []) for selection in ctx.selections)
        rows.append(
            {
                "name": _text(route.get("name")) or product_id,
                "product_id": product_id,
                "topic": _text(route.get("topic")),
                "topic_label": TOPIC_LABELS.get(_text(route.get("topic")), _text(route.get("topic"))),
                "used": used,
                "selected": selected,
                "evidence_count": len(evidence),
                "coverage_subjects": len(queried_subjects),
                "coverage_states": dict(states),
                "note": (
                    "已查询；详见证据及覆盖状态" if used else
                    "已确认但未查询；未查不等于零" if selected else "未查询；仅保留覆盖账本记录"
                ),
            }
        )
    return rows


def _tools_from_history(ctx: _Context) -> list[str]:
    tools: list[str] = []
    for item in ctx.run_history:
        if not isinstance(item, Mapping):
            continue
        if isinstance(item.get("query_tools"), list):
            names = item["query_tools"]
        else:
            # Historical reports predate the query-only tools.
            names = [item.get(key) for key in ("tool", "tool_name", "operation", "op", "stage")]
        for name in names:
            value = _text(name)
            if value and value not in tools:
                tools.append(value)
    return tools


def _quality_report(ctx: _Context) -> dict[str, Any]:
    N = len(ctx.confirmed_ids)
    overview = ctx.stage == OVERVIEW_STAGE
    outcomes = Counter(mapping.get("outcome") for mapping in ctx.mappings)
    coverage_states = Counter(_text(record.get("state")) for record in ctx.coverage)
    evidence_status = Counter(_ev_status(record) for record in ctx.evidence)
    quality_flags = Counter(
        str(flag)
        for record in ctx.evidence
        for flag in (record.get("quality_flags") or [])
    )
    known_industry = sum(1 for profile in ctx.profile_by_id.values() if profile.get("industry_l1") or profile.get("industry_l2"))
    known_size = sum(1 for profile in ctx.profile_by_id.values() if profile.get("size"))
    known_region = sum(1 for profile in ctx.profile_by_id.values() if profile.get("province"))
    known_keywords = sum(1 for profile in ctx.profile_by_id.values() if profile.get("keywords"))
    known_legal_form = sum(1 for profile in ctx.profile_by_id.values() if profile.get("legal_form"))
    known_enterprise_type = sum(1 for profile in ctx.profile_by_id.values() if profile.get("enterprise_type"))
    known_oper_status = sum(1 for profile in ctx.profile_by_id.values() if profile.get("oper_status"))
    known_founding_year = sum(1 for profile in ctx.profile_by_id.values() if profile.get("found_year") is not None)
    known_age = sum(1 for profile in ctx.profile_by_id.values() if profile.get("age_years") is not None)
    known_qualification = sum(
        1
        for profile in ctx.profile_by_id.values()
        if any(profile.get(flag_key) is not None for flag_key, _ in QUALIFICATION_FLAGS)
    )
    known_city = sum(1 for profile in ctx.profile_by_id.values() if profile.get("city"))
    known_district = sum(
        1
        for profile in ctx.profile_by_id.values()
        if profile.get("city") and profile.get("district")
    )
    known_headcount = sum(1 for profile in ctx.profile_by_id.values() if profile.get("headcount_band"))
    headcount_sources = Counter(
        _text(profile.get("headcount_source"))
        for profile in ctx.profile_by_id.values()
        if _text(profile.get("headcount_source"))
    )

    def original_size_text(profile: Mapping[str, Any]) -> str:
        sources = profile.get("source_values")
        if isinstance(sources, Mapping) and "size" in sources:
            return _text(sources.get("size"))
        return _text(profile.get("size"))

    known_size_any = sum(1 for profile in ctx.profile_by_id.values() if original_size_text(profile))
    keywords_truncated_subjects = sum(1 for profile in ctx.profile_by_id.values() if profile.get("keywords_truncated"))
    members_unique = len({member.get("subject_id") for member in ctx.members if member.get("subject_id")})
    duplicate_codes = Counter(
        _text(profile.get("social_credit_code"))
        for profile in ctx.profile_by_id.values()
        if _text(profile.get("social_credit_code"))
    )
    duplicate_code_groups = {code: count for code, count in duplicate_codes.items() if count > 1}
    selected_topics = {_text(item.get("topic")) for item in ctx.selections if _text(item.get("topic"))}
    observed_topics = _topics_with_evidence(ctx)
    # Per product, never summed across products: a subject selected for two
    # products in one topic is still one enterprise.
    topic_coverage: dict[str, dict[str, Any]] = {}
    for row in _topic_coverage_rows(ctx):
        topic = _text(row.get("topic"))
        if topic not in DEEP_TOPICS:
            continue
        product_id = _text(row.get("product_id"))
        topic_coverage.setdefault(topic, {})[product_id] = {
            "A": int(row.get("A") or 0),
            "K": int(row.get("K") or 0) if row.get("K") is not None else None,
            "H": int(row.get("H") or 0) if row.get("H") is not None else None,
            "period": row.get("period") or "",
        }
    product_ids_for_period = set(ctx.evidence_by_product)
    product_ids_for_period.update(product_id for _subject, product_id in ctx.coverage_by_key)
    mixed_period_products = {
        product_id: _product_period_label(ctx, product_id, ctx.evidence_by_product.get(product_id, []))
        for product_id in sorted(product_ids_for_period)
        if product_id in ROUTES
        and _product_period_label(ctx, product_id, ctx.evidence_by_product.get(product_id, [])).startswith("混合口径")
    }
    gaps: list[str] = []
    if ctx.mode == "dry-run":
        gaps.append(
            "dry-run：未向数据源发起主体或基础资料查询"
            if overview
            else "dry-run：未向数据源发起主体或专题查询"
        )
    if outcomes.get("ambiguous", 0):
        gaps.append(f"待确权行 {outcomes.get('ambiguous', 0)}")
    if outcomes.get("unmatched", 0):
        gaps.append(f"未匹配行 {outcomes.get('unmatched', 0)}")
    if coverage_states.get("not_queried", 0):
        gaps.append(f"未查询覆盖 {coverage_states.get('not_queried', 0)}")
    if coverage_states.get("error", 0):
        gaps.append(f"错误覆盖 {coverage_states.get('error', 0)}")
    if evidence_status.get("truncated", 0):
        gaps.append(f"截断证据 {evidence_status.get('truncated', 0)}")
    if keywords_truncated_subjects:
        gaps.append(f"{keywords_truncated_subjects} 家主体的业务标签词表只部分可见；不据此判断无相关标签")
    if evidence_status.get("not_disclosed", 0):
        gaps.append(f"未披露字段 {evidence_status.get('not_disclosed', 0)}")
    if not ctx.complete:
        gaps.append("运行标记为部分覆盖/未完成")
    if duplicate_code_groups:
        gaps.append(f"{len(duplicate_code_groups)} 个信用代码对应多个 subject_id，需核对是否重复主体")
    if overview and N:
        if known_size < N:
            gaps.append(
                f"规模档位未取得 {N - known_size} 家；员工人数区间不折算为公司规模档位"
            )
        if known_headcount < N:
            gaps.append(f"员工人数区间未取得 {N - known_headcount} 家")
        if known_city and known_district < known_city:
            gaps.append(
                f"{known_city - known_district} 家只有城市、没有可识别具体区县；占位区县未计入"
            )
    rate_fields = (
        (known_industry + known_size_any + known_region + known_keywords)
        if overview
        else (known_industry + known_size + known_region + known_keywords)
    )
    base_rate = rate_fields / (4 * N) if N else 0.0
    return {
        "input_rows": len(ctx.rows),
        "identity_rows": len(ctx.identities),
        "mapped_rows": outcomes.get("matched", 0) + outcomes.get("duplicate_row", 0),
        "counted_rows": sum(1 for mapping in ctx.mappings if mapping.get("counted_in_N") is True),
        "unique_subjects": N,
        "profile_count": len(ctx.profile_by_id),
        "unresolved_rows": outcomes.get("ambiguous", 0) + outcomes.get("unmatched", 0),
        "ambiguous_rows": outcomes.get("ambiguous", 0),
        "unmatched_rows": outcomes.get("unmatched", 0),
        "excluded_rows": outcomes.get("excluded", 0),
        "not_queried_rows": outcomes.get("not_queried", 0),
        "duplicate_rows": outcomes.get("duplicate_row", 0),
        "candidate_records": len(ctx.candidates),
        "evidence_records": len(ctx.evidence),
        "coverage_records": len(ctx.coverage),
        "members_records": len(ctx.members),
        "members_unique_subjects": members_unique,
        "cohort_count": len(ctx.cohorts),
        "user_group_count": sum(1 for cohort in ctx.cohorts if cohort.get("source") == "user_group"),
        "rule_group_count": sum(1 for cohort in ctx.cohorts if cohort.get("source") == "rule"),
        "outcome_counts": dict(outcomes),
        "coverage_state_counts": dict(coverage_states),
        "evidence_status_counts": dict(evidence_status),
        "quality_flag_counts": dict(quality_flags),
        "topics_selected": [] if overview else sorted(selected_topics),
        "topics_with_evidence": [] if overview else sorted(observed_topics),
        "topic_coverage": {} if overview else topic_coverage,
        "mixed_period_products": {} if overview else mixed_period_products,
        "base_field_known": (
            {
                "industry": known_industry,
                "size_tier": known_size,
                "size_original_text": known_size_any,
                "headcount_band": known_headcount,
                "headcount_sources": dict(headcount_sources),
                "legal_form": known_legal_form,
                "enterprise_type": known_enterprise_type,
                "oper_status": known_oper_status,
                "province": known_region,
                "city": known_city,
                "district": known_district,
                "keywords": known_keywords,
                "founding_year": known_founding_year,
                "age_years": known_age,
                "qualification": known_qualification,
                "keywords_truncated_subjects": keywords_truncated_subjects,
                "N": N,
            }
            if overview
            else {
                "industry": known_industry,
                "size": known_size,
                "province": known_region,
                "keywords": known_keywords,
                "keywords_truncated_subjects": keywords_truncated_subjects,
                "N": N,
            }
        ),
        "core_field_coverage_pct": round(base_rate * 100, 1),
        "duplicate_credit_code_groups": duplicate_code_groups,
        "denominator_checks": {
            "N": N,
            "profile_count": len(ctx.profile_by_id),
            "counted_rows": sum(1 for mapping in ctx.mappings if mapping.get("counted_in_N") is True),
            "members_unique_subjects": members_unique,
            "consistent": (
                N == len(ctx.profile_by_id)
                and N == sum(1 for mapping in ctx.mappings if mapping.get("counted_in_N") is True)
                and members_unique <= N
            ),
        },
        "warnings": list(dict.fromkeys(ctx.warnings))[:20],
        "data_gaps": gaps,
        "complete": ctx.complete,
        "mode": ctx.mode,
        "stage": ctx.stage,
        "snapshot_id": ctx.snapshot_id,
        "as_of": ctx.as_of,
        "period": ctx.period_label,
        "dry_run": ctx.mode == "dry-run",
        "has_profiles": bool(ctx.profile_by_id),
        "has_topics": False if overview else any(row.get("row_kind") == "summary" for row in ctx.topic_rows),
    }


def _assemble_report(ctx: _Context) -> dict[str, Any]:
    N = len(ctx.confirmed_ids)
    overview = ctx.stage == OVERVIEW_STAGE
    profiles = list(ctx.profile_by_id.values())
    discovery = {"patterns": [], "questions": []}
    recommendations = []
    if not overview:
        # Previous topic attempts prevent re-querying; only consented subjects
        # and products in this window can support a new finding.
        approved = defaultdict(set)
        for selection in ctx.selections:
            for pid in selection.get("product_ids") or ():
                approved[pid].update(selection.get("subject_ids") or ())

        def in_scope(row):
            pid, sid = row.get("product_id"), row.get("subject_id")
            route = ROUTES.get(pid)
            return sid in ctx.confirmed_set and route is not None and (
                route["topic"] in BASE_TOPICS or sid in approved.get(pid, ())
            )

        observed = [r for r in ctx.evidence if in_scope(r)]
        metrics = [r for r in ctx.topic_rows if r.get("row_kind") == "subject" and in_scope(r)]
        plan = build_research_plan(ctx.business, ctx.goal, profiles, metrics, ctx.coverage, observed)
        discovery["questions"] = plan["questions"]
        if plan["interests"]:
            discovery["patterns"] = discover_patterns(profiles, metrics, plan["interests"], observed)
        recommendations = plan["recommendations"]
    core = {
        "mappings": ctx.mappings,
        "candidates": ctx.candidate_rows,
        "profiles": profiles,
        "members": sorted(ctx.members, key=lambda item: (item.get("cohort_key") or "", item.get("subject_id") or "")),
        "distributions": ctx.distributions,
        "crosses": ctx.crosses,
        "cohorts": ctx.cohorts,
        "topics": ctx.topic_rows,
        "evidence": [],
        "coverage": [],
        "models": [],
        "dimension_discovery": discovery,
        "recommendations": recommendations,
        "local_labels": [] if overview else ctx.local_labels,
    }
    for record in ctx.evidence:
        item = dict(record)
        subject_id = _ev_subject(item)
        if subject_id:
            item["subject_id"] = subject_id
            item.setdefault("entity_id", subject_id)
            item.setdefault("enterprise_name", ctx.subject_name(subject_id))
        core["evidence"].append(item)
    for record in ctx.coverage:
        item = dict(record)
        subject_id = _text(item.get("subject_id"))
        if subject_id and subject_id in ctx.profile_by_id:
            item.setdefault("enterprise_name", ctx.subject_name(subject_id))
        core["coverage"].append(item)

    source = {
        "mcp_server": "customer-cohort-profile-mcp-server",
        "tools": _tools_from_history(ctx),
        "products": _product_rows(ctx),
        "snapshot_id": ctx.snapshot_id,
        "run_key": ctx.run_key,
        "period": ctx.period_label,
        "generated_at": ctx.generated_at,
        "mode": ctx.mode,
        "stage": ctx.stage,
        "complete": ctx.complete,
        "as_of": ctx.as_of,
        "sources": [
            {
                "snapshot_id": ctx.snapshot_id,
                "view": view,
                "records": len(ctx.views.get(view) or []),
                "used": bool(ctx.views.get(view)),
            }
            for view in ("identities", "candidates", "subjects", "evidence", "coverage")
        ],
        "quality_report": _quality_report(ctx),
    }
    # Section fill rate measures publication structure, not data accuracy.
    required_sections = (
        OVERVIEW_REQUIRED_SECTIONS
        if overview
        else (
            "mappings",
            "candidates",
            "profiles",
            "members",
            "distributions",
            "crosses",
            "cohorts",
            "topics",
            "evidence",
            "coverage",
            "models",
            "recommendations",
        )
    )
    filled = sum(1 for key in required_sections if core.get(key))
    source["quality_report"]["section_fill_rate"] = round(filled / len(required_sections), 4)

    subject = {
        "type": "customer_cohort",
        "list_label": "存量客户名单",
        "row_count": len(ctx.rows),
        "enterprise_count": N,
        "business": ctx.business,
        "goal": ctx.goal,
        "cohort_count": len(ctx.cohorts),
        "user_group_count": sum(1 for cohort in ctx.cohorts if cohort.get("source") == "user_group"),
        "rule_group_count": sum(1 for cohort in ctx.cohorts if cohort.get("source") == "rule"),
        "mode": ctx.mode,
        "stage": ctx.stage,
        "as_of": ctx.as_of,
        "snapshot_id": ctx.snapshot_id,
        "period": ctx.period_label,
        "complete": ctx.complete,
        "run_key": ctx.run_key,
    }
    products_used = [row for row in source["products"] if row.get("used")]
    caliber = {
        "match_target": "存量客户名单（不是单企报告）",
        "match_type": (
            "信用代码/确切全称核对；简称、曾用名和歧义只走候选核实。"
            "重复行共享主体，分支/子公司不自动合并。"
        ),
        "statistical_unit": "已确认独立主体（subject_id）；N 按主体去重，不按名单行计。",
        "data_scope": (
            f"读取本地名单与已下载的数据快照；实际使用 {len(products_used)} 个产品、"
            f"{len(ctx.evidence)} 条证据、{len(ctx.coverage)} 条覆盖记录。"
        ),
        "products": [
            f"{row.get('name')}（{row.get('product_id')}，{row.get('topic_label')}）"
            for row in products_used
        ],
        "period": ctx.period_label,
        "as_of": ctx.as_of,
        "business": ctx.business,
        "goal": ctx.goal,
        "denominators": {
            "N": "名单内已确认、去重后的独立主体数。",
            "A": "该维度/专题适用并实际纳入的主体数；未查、错误、不适用不进 A。",
            "K": "A 中能对该特征作出判断的主体数。",
            "H": "K 中命中/有正或已观测记录的主体数；真实零不是命中。",
            "rate_known": "H/K，仅当 K>0；表示已知样本中的占比。",
            "rate_all": "H/N，仅当 K>0；不是原始名单或全市场发生率。",
        },
        "definitions": {
            "keywords": "企业标签、产品标签、行业名称与主营描述的短标签；多标签逐值计，合计可大于 N。",
            "size": "企业指标 enterpriseSize；缺失时才用工商/标签的规模辅助字段，并保留来源。",
            "industry": "工商照面的国标行业层级；注册行业不等于实际业务或采购结构。",
            "region": "注册省市；办公地、招聘地、销售地、项目地分别保留。",
            "topic_hit": "仅对已确认专题和已取得证据计算；记录数不是客户数。",
            "zero": "来源真实零与缺失/未披露/未查询分开；未披露不填 0。",
            "snapshot": "基础字段为当前登记/标签快照；历史结论只来自带日期的来源记录。",
            "models": "本报告不生成模型判断；建模结果由建模层另行写入 models。",
        },
        "limit": (
            "没有市场基准，不能把名单内占比写成市场份额；公开/已收录记录不是全量；"
            "快照不能还原任意历史时点；共现不等于因果，历史资料不等于采购意向。"
        ),
        "mode": ctx.mode,
        "stage": ctx.stage,
    }
    if overview:
        caliber.update(
            {
                "data_scope": (
                    "读取本地名单与已下载的基础/身份/条件补全快照；"
                    f"实际使用 {len(products_used)} 个基础类产品、"
                    f"{len(ctx.evidence)} 条证据、{len(ctx.coverage)} 条覆盖记录。"
                ),
                "denominators": {
                    "N": "名单内已确认、去重后的独立主体数。",
                    "A": "该维度适用并实际纳入的主体数；不适用或不纳入不进 A。",
                    "K": "A 中能对该特征作出判断的主体数。",
                    "H": "K 中命中或已观测到该特征的主体数；真实零不是命中。",
                    "rate_known": "H/K，仅当 K>0；表示已知样本中的占比。",
                    "rate_all": "H/N，仅当 K>0；不代表市场发生率。",
                },
                "definitions": {
                    "identity": "按信用代码/确切全称核对并去重；重复行共享主体，分支/子公司不自动合并。",
                    "industry": "注册国标行业大类；行业门类、中类和小类不混算。",
                    "legal_form": "由注册企业类型归并的法定形式；不推断控股、集团或经营角色。",
                    "enterprise_type": "工商登记企业类型明细；与法定形式分列。",
                    "oper_status": "当前登记经营状态；注销、吊销、清算不并入在营（存续）。",
                    "size": "仅明确的大/中/小/微档位；员工人数区间不折算档位。",
                    "headcount_band": "来源员工人数区间，保留区间标签；不折算档位，也不合并重叠区间。",
                    "keywords": "企业标签、产品标签和产品类目中的可解析短标签；多标签逐值计，不用行业名或企业名充当关键词。",
                    "age_band": "仅按完整成立日期与资料截至日计算；只有年份/月份精度的不推断精确年龄。",
                    "qualification": "仅来源明确为“是/否”的资质标记；每项有独立已知分母，未知不等于“否”。",
                    "region": "注册省份、城市和具体区县；注册地不等于生产地、销售地或客户所在地。",
                    "zero": "来源真实零与缺失/未披露/未查询分开；未披露不填 0。",
                    "snapshot": "只描述当前登记/标签快照，不还原历史趋势。",
                },
                "limit": (
                    "没有市场基准，不能把名单内计数写成市场份额；公开/已收录记录不是全量；"
                    "快照不能还原任意历史时点；注册地址不等于生产地、销售地或客户所在地；"
                    "未知、缺失和未查询均不等于否或零。"
                ),
            }
        )
    report = {
        "report_type": REPORT_TYPE,
        "title": f"{ctx.business}存量客户群体画像报告" if ctx.business else "存量客户群体画像报告",
        "subject": subject,
        "abstract": "" if overview else _abstract(ctx),
        "summary": "" if overview else _summary(ctx),
        "executive_summary": [] if overview else _executive_summary(ctx),
        "metrics": _overview_metrics(ctx) if overview else _metrics(ctx),
        "caliber": caliber,
        "core_analysis": core,
        "insights": [] if overview else ctx.insights,
        "data_source": source,
    }
    return report


REQUIRED_SECTIONS = (
    "mappings",
    "candidates",
    "profiles",
    "members",
    "distributions",
    "crosses",
    "cohorts",
    "topics",
    "evidence",
    "coverage",
    "models",
    "recommendations",
)


def refresh_quality(report: Mapping[str, Any]) -> dict[str, Any]:
    """Refresh the repository-mandated section coverage fields in place.

    The main controller calls this again after the modelling layer fills
    ``core_analysis.models``; this function never changes any report content.
    ``coverage_pct`` is the share of required report sections with at least one
    row.  It is not field accuracy, data completeness or a pass/fail score.
    """
    if not isinstance(report, Mapping):
        return {}
    updated = report if isinstance(report, dict) else dict(report)
    core = updated.get("core_analysis") if isinstance(updated.get("core_analysis"), Mapping) else {}
    subject = updated.get("subject") if isinstance(updated.get("subject"), Mapping) else {}
    sections = (
        list(OVERVIEW_REQUIRED_SECTIONS)
        if _text(subject.get("stage")) == OVERVIEW_STAGE
        else list(REQUIRED_SECTIONS)
    )
    populated = sum(1 for key in sections if core.get(key))
    total = len(sections)
    empty = total - populated
    data_source = updated.get("data_source") if isinstance(updated.get("data_source"), dict) else {}
    quality = data_source.get("quality_report") if isinstance(data_source.get("quality_report"), dict) else {}
    quality["total_sections"] = total
    quality["populated_sections"] = populated
    quality["empty_sections"] = empty
    quality["coverage_pct"] = round((populated / total) * 100) if total else 0
    quality["section_fill_rate"] = round(populated / total, 4) if total else 0.0
    data_source["quality_report"] = quality
    updated["data_source"] = data_source
    return updated


def build_report(
    rows: Sequence[Mapping[str, Any]],
    views: Mapping[str, Any],
    meta: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the standard cohort report from local rows and MCP page records.

    ``rows``, ``views`` and ``meta`` use the shapes documented in
    ``references/analysis.md``.  The function is pure: it does not query the
    MCP, write files, train models or render any format.

    ``stage == "overview"`` analyzes only base/identity/supplement records.
    It selects publishable questions from the existing facts, without running
    topic routing, discovery, cohorts, models or recommendations. The stated
    purpose can order supported questions, but is not projected as evidence.
    """
    stage = _text(meta.get("stage")) if isinstance(meta, Mapping) else ""
    overview = stage == OVERVIEW_STAGE
    purpose = {key: _text(meta.get(key)) for key in ("business", "goal")} if overview else {}
    if overview:
        views = _overview_only_views(views)
        meta = _overview_only_meta(meta)
    ctx = _Context(rows, views, meta)
    _build_profiles(ctx)
    if overview:
        normalize_base_profiles(ctx.profile_by_id.values())
        _apply_overview_age_fields(ctx)
    _build_mappings(ctx)
    if overview:
        _build_distributions(ctx)
        _build_crosses(ctx)
    else:
        _build_cohorts(ctx)
        _build_distributions(ctx)
        _build_crosses(ctx)
        _build_topics(ctx)
        _build_insights(ctx)
    report = _assemble_report(ctx)
    if overview:
        write_overview(report, **purpose)
    else:
        try:
            from portfolio_risk_dual import build_risk_dual_from_records
        except ImportError:
            build_risk_dual_from_records = None
        if build_risk_dual_from_records is not None:
            core = report.get("core_analysis") or {}
            risk_dual = build_risk_dual_from_records(
                core.get("profiles") or (),
                core.get("evidence") or (),
                core.get("coverage") or (),
                as_of=(report.get("subject") or {}).get("as_of") or "",
                period=meta.get("period") if isinstance(meta, Mapping) else None,
            )
            if risk_dual:
                core["risk_dual_track"] = risk_dual
                by_sid = {row["subject_id"]: row for row in risk_dual.get("enterprises") or ()}
                for profile in core.get("profiles") or ():
                    sid = profile.get("subject_id")
                    if sid in by_sid:
                        profile["risk_dual_track"] = by_sid[sid]
    return refresh_quality(report)
