"""Offline discovery of additional cohort dimensions.

The public entry point is :func:`discover_patterns`.  It is a pure function:
it reads a report-normalised ``profiles`` list, the frozen subject-topic
``topic_rows``, the routing ``interests`` and the unchanged wire ``evidence``
list, and returns at most three patterns.  It never calls the MCP, never reads
a roster file, never renders a report and never predicts a future purchase.

Discovery rules
---------------
* A pattern is either a *deep* fact (a profile-feature cohort, or two
  materially distinct deep-topic facts, with explicit source-backed positive
  evidence) or a *profile pair* (two independent profile features that
  materially co-occur).  Profile-only patterns require a literal business
  ``term:<text>`` anchor from routing and evidence for both feature values;
  they are not a way to re-publish the baseline distributions.  Generic
  industry × taxonomy-keyword pairs and taxonomy-overlapping labels are
  rejected.
* The positive side of a deep pattern must be an explicit numeric value above
  zero with a known unit and period, or a boolean ``True`` with an exact flag
  record and period.  A non-empty list, a truthy text, a negative number,
  ``False`` and an explicit cumulative zero are never positives.  Missing
  evidence is unknown, never a negative: a subject without a row is not
  counted in ``K``.  A genuine ``0`` with an explicit evidence row is a known
  non-hit and is counted in ``K``.
* Some products publish only affirmative records and no explicit zeros.  In
  that case a comparative lift claim is forbidden; the function may return a
  clearly labelled *observed repeated combination* when at least
  ``MIN_SUPPORT_H`` exact positives exist.  Its finding has no percentage,
  no lift and no rest-of-roster comparison unless the source also disclosed
  explicit zeros.
* ``K`` is **cohort-conditional**, not the whole roster: subjects matching the
  pattern's condition for which the asserted metric/feature is explicitly
  known (positive or zero).  ``H`` is the positive/co-occurring subset with
  exact evidence.  ``N`` is the full roster of confirmed, de-duplicated
  subjects (the same contract as the renderer and workbook).  The cohort
  size, unknown count and any usable rest comparison are stated in the
  finding/limit.
* Only these feature families can define a cohort: industry, size, geography,
  age, keyword and qualification.  Enterprise names, credit codes, row ids,
  local/CRM labels and free-text descriptions are never used.  Only one
  industry level is used, and a geography × size cohort is rejected as
  baseline-only rather than discovery.  Keyword and qualification families
  are the only ones that can carry a profile-only pair.
* Deep × deep pairs require different topics, materially distinct metric
  families (headcount, investment, promotion, web, organization, IP,
  financial, trade, facility, projects) and compatible periods (both
  snapshots, or the same disclosed event period).  They are gated by the
  relevant topic interests or literal business terms.
* Metric names that are coverage/record/field counts, distributions, ranges,
  dates, ratios, scores or ranks are rejected.  A false flag is a known
  non-hit and never a positive.  The ``risk`` topic is excluded: public legal
  records are not treated as a desirability signal.
* Evidence ids are taken from the exact matching source field(s), not from a
  profile's blanket ``evidence_ids`` list.  The returned list is capped and
  accompanied by ``evidence_ids_truncated`` plus representative
  subject↔evidence pairs; every positive subject id is still returned.
* Without a relevant topic, a literal business term, or a specific anchored
  facet, the function returns ``[]`` instead of forcing generic industry or
  baseline patterns.

Documented thresholds
---------------------
``MIN_COHORT = 3``
    The cohort must contain at least three profiles.
``MIN_H = 2``
    At least two positive, exactly evidenced subjects are required.
``MIN_K = 3``
    At least three subjects must have a known positive/zero status.
``MIN_COVERAGE = 0.30``
    For deep patterns, at least 30% of the cohort must have a known status.
    Profile-only pairs use ``MIN_PAIR_COVERAGE = 0.50`` because profile/flag
    completeness is expected to be higher than a sampled deep product.
``MIN_REST_KNOWN = 3``
    The comparison group must have at least three known subjects.
``MIN_RATE_DIFF = 0.20`` and ``MIN_LIFT = 1.5``
    The cohort rate must be at least 20 percentage points and 1.5× the rest
    rate; when the rest rate is zero, ``H >= 2`` is sufficient.
``MIN_SUPPORT_H = 3`` and ``MIN_SUPPORT_COVERAGE = 0.15``
    A source that only publishes affirmative records may still support an
    *observed repeated combination*: at least three exact positive subjects
    and 15% known status in the cohort.  No rate or lift is reported unless
    the source also disclosed explicit zeros.
``MAX_COHORT_SHARE = 0.80``
    A cohort covering more than 80% of the roster is baseline, not an
    additional dimension.
``MAX_PATTERNS = 3``, ``MAX_SUBJECT_OVERLAP = 0.60``
    At most three patterns; a later pattern may not share 60% or more of its
    positive subjects with an earlier one, and a facet/relationship is used
    only once.
``MAX_ATOMS_PER_FAMILY = 12`` and ``MAX_CANDIDATES_PER_FACET = 30``
    Bound the data-driven pair search.  Values are taken from the roster and
    ranked by observed support, never from a fixed value bank.
``MAX_EVIDENCE_IDS = 24`` and ``MAX_EVIDENCE_PAIRS = 6``
    Output caps with explicit truncation flags.  Evidence is sorted for
    deterministic results.

An empty or unrecognised ``interests`` list returns ``[]``: without the
user's own offer/goal there is no defensible business relevance, so the
function does not manufacture one.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

MIN_COHORT = 3
MIN_H = 2
MIN_K = 3
MIN_SUPPORT_H = 3
MIN_SUPPORT_COVERAGE = 0.15
MIN_COVERAGE = 0.30
MIN_PAIR_COVERAGE = 0.50
MIN_REST_KNOWN = 3
MIN_RATE_DIFF = 0.20
MIN_LIFT = 1.5
MAX_COHORT_SHARE = 0.80
MAX_PATTERNS = 3
MAX_SUBJECT_OVERLAP = 0.60
MAX_EVIDENCE_IDS = 24
MAX_EVIDENCE_PAIRS = 6
MAX_PAIR_EVIDENCE_IDS = 3
MAX_ATOMS_PER_FAMILY = 12
MAX_CANDIDATES_PER_FACET = 30
MAX_DEEP_PAIR_CANDIDATES = 60

BASE_TOPICS = frozenset({"base", "supplement", "identity"})
DEEP_TOPICS = frozenset(
    {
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
        "risk",
    }
)
EXCLUDED_TOPICS = frozenset({"risk"})

TOPIC_LABEL_TO_KEY = {
    "工商基础": "base",
    "条件补全": "supplement",
    "身份核实": "identity",
    "生产制造": "factory",
    "渠道布局": "channel",
    "招投标项目": "projects",
    "建筑工程": "construction",
    "进出口贸易": "trade",
    "餐饮连锁": "food_chain",
    "电商经营": "estore",
    "技术研发": "technology",
    "办公场所": "office",
    "组织与集团": "organization",
    "用工与经营规模": "workforce",
    "经营表现": "performance",
    "上市披露": "listed",
    "投资布局": "investment",
    "推广触达": "promotion",
    "官网与域名": "website",
    "法律与经营风险": "risk",
}
TOPIC_KEY_TO_LABEL = {value: key for key, value in TOPIC_LABEL_TO_KEY.items()}

FAMILY_LABELS = {
    "industry": "行业",
    "size": "规模",
    "geography": "地区",
    "age": "成立年限",
    "keyword": "关键词",
    "qualification": "资质",
}
FAMILY_ORDER = {
    "industry": 0,
    "geography": 1,
    "size": 2,
    "age": 3,
    "keyword": 4,
    "qualification": 5,
}
HIGH_INFORMATION_FAMILIES = frozenset({"keyword", "qualification"})

INDUSTRY_FIELDS = (
    "industry.secondIndustry",
    "firstIndustry",
    "industry.firstIndustry",
    "industry.thirdIndustry",
    "industry.fourthIndustry",
    "industry",
)
SIZE_FIELDS = ("enterpriseSize", "calEnterpriseScale", "enterpriseScaleAlgValue")
PROVINCE_FIELDS = ("addressValue.province",)
CITY_FIELDS = ("addressValue.city",)
FOUND_TIME_FIELDS = ("foundTime",)
KEYWORD_FIELDS = ("businessTags", "tagNames", "productCategoriesStatInfo")

QUALIFICATION_FIELDS = (
    ("高新技术企业", "isHighTechEnterprise", "is_high_tech"),
    ("专精特新", "isSpecializedAndNew", "is_specialized_and_new"),
    ("专精特新小巨人", "isSpecializedAndNewGiant", "is_specialized_and_new_giant"),
    ("上市标记", "hasStock", "has_stock"),
    ("独角兽企业", "isUnicornEnterprise", "is_unicorn"),
    ("瞪羚企业", "isGazelleEnterprise", "is_gazelle"),
    ("规上工业", "isAboveScaleIndustry", "is_above_scale_industry"),
    ("限上批发零售", "isAboveScaleWholesaleRetail", "is_above_scale_wholesale_retail"),
    ("限上住宿餐饮", "isAboveScaleAccommodationCatering", "is_above_scale_accommodation_catering"),
    ("规上服务", "isAboveScaleService", "is_above_scale_service"),
)
QUALIFICATION_BY_FIELD = {field: label for label, field, _key in QUALIFICATION_FIELDS}
QUALIFICATION_PROFILE_KEYS = {
    key: label for label, _field, key in QUALIFICATION_FIELDS if key
}

GENERIC_KEYWORDS = frozenset(
    {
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
        "解决方案",
    }
)

UNKNOWN_TEXTS = frozenset(
    {
        "",
        "未披露",
        "未知",
        "不详",
        "暂无",
        "不适用",
        "不适用（n/a）",
        "n/a",
        "na",
        "none",
        "null",
        "-",
        "—",
        "无数据",
    }
)

METRIC_BAD_TOKENS = (
    "专题覆盖",
    "覆盖",
    "记录条数",
    "条数",
    "记录数",
    "记录",
    "字段",
    "明细",
    "报告",
    "分布",
    "构成",
    "比例",
    "占比",
    "同比",
    "增长",
    "率",
    "评分",
    "等级",
    "排名",
    "日期",
    "时间",
    "年份",
    "月份",
    "期间",
    "状态",
    "已披露",
)

METRIC_CAVEATS = (
    ("招聘", "招聘记录数，不等于净增员或当前招聘需求"),
    ("社保", "单一险种参保人数，不是员工总数"),
    ("保险", "单一险种参保人数，不是员工总数"),
    ("投资", "已披露投资/累计快照，不等于本期间新增、控股关系或可投资资金"),
    ("融资", "融资记录，不代表采购预算或当前资金需求"),
    ("专利", "公开/登记记录，不等于交易、采购或技术能力结论"),
    ("软著", "登记记录，不等于销售或采购需求"),
    ("证书", "证书记录，不等于采购需求或当前有效"),
    ("标准", "标准记录，不等于采购需求"),
    ("销售", "来源销售/营收字段，不代表企业总营收或预算"),
    ("营收", "来源营收字段，不代表企业总营收或预算"),
    ("金额", "来源金额仅按原单位描述，不做换算"),
    ("店铺", "店铺/平台记录不等于企业总营收"),
    ("官网", "官网/域名标记不等于归属已验证、可访问或采购需求"),
    ("推广", "推广渠道/链接不等于花费、曝光或转化"),
    ("订单", "订单记录不等于完整贸易流水"),
    ("人数", "来源人数为单一字段计数，不等于员工总量"),
)

METRIC_FAMILY_TOKENS = (
    ("recruitment", ("招聘", "岗位", "学历")),
    ("headcount", ("社保", "保险", "从业人数", "员工", "人员规模", "参保")),
    ("investment", ("对外投资", "投资", "被投", "持股")),
    ("promotion", ("推广", "投放", "广告", "曝光")),
    ("web", ("官网", "域名", "备案", "网站", "https", "独立站")),
    ("organization", ("分支机构", "总公司", "母公司", "子公司", "集团", "分支")),
    ("ip", ("专利", "软著", "著作权", "商标", "标准", "证书")),
    ("financial", ("营收", "收入", "利润", "纳税", "资产", "负债", "融资", "金额")),
    ("trade", ("出口", "进口", "贸易", "订单", "报关", "海关")),
    ("facility", ("工厂", "门店", "店铺", "办公", "渠道", "产线", "设备")),
    ("projects", ("项目", "招投标", "中标", "合同", "工程")),
)


# ---------------------------------------------------------------------------
# Small deterministic helpers
# ---------------------------------------------------------------------------


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple, dict, set)):
        return default
    return str(value).strip()


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        text = value.strip().replace(",", "").replace("，", "")
        if not text:
            return None
        match = re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", text)
        if match:
            number = float(text)
            return number if math.isfinite(number) else None
    return None


def _as_int(value: Any) -> int | None:
    number = _num(value)
    if number is None:
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number)


def _yes_no(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().casefold()
        if text in {"true", "yes", "y", "1", "是", "有", "上市"}:
            return True
        if text in {"false", "no", "n", "0", "否", "无", "未上市"}:
            return False
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = _num(value)
        if number == 1:
            return True
        if number == 0:
            return False
    return None


def _clean_unit(value: Any) -> str:
    text = _text(value)
    if text.casefold() in {"", "none", "unknown", "未知", "不适用", "n/a", "na"}:
        return ""
    if text in {"%", "％"}:
        return ""
    return text


def _clean_category(value: Any) -> str:
    text = _text(value)
    if text.casefold() in UNKNOWN_TEXTS:
        return ""
    return text


def _normalised(value: Any) -> str:
    text = _text(value).strip().strip("\"'“”‘’")
    text = re.sub(r"\s+", " ", text)
    return text.casefold()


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


def _labels(raw: Any) -> list[str]:
    """Return individually parsed source labels.

    Lists are kept item by item.  JSON-encoded lists and common separators in
    text values are parsed only when they produce complete labels; truncated
    JSON punctuation is never turned into a keyword.
    """

    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        return [_text(item) for item in raw if _text(item) and not isinstance(item, (list, tuple, dict, set))]
    if isinstance(raw, Mapping):
        return []
    text = _text(raw)
    if not text:
        return []
    if text.startswith("[") or text.startswith("{"):
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            return [_text(item) for item in parsed if _text(item) and not isinstance(item, (list, tuple, dict, set))]
        if isinstance(parsed, Mapping):
            return []
        quoted = re.findall(r'"([^"]+)"', text)
        if quoted:
            return [item for item in quoted if item]
        return []
    if any(separator in text for separator in ("、", "，", ",", "；", ";", "|")):
        return [part.strip() for part in re.split(r"[、，,；;|]+", text) if part.strip()]
    return [text]


def _field_matches(source: str, field: str) -> bool:
    source = _text(source)
    field = _text(field)
    if not source or not field:
        return False
    if source == field:
        return True
    if source.endswith("." + field):
        return True
    if source.startswith(field + "."):
        return True
    return False


def _split_fields(value: Any) -> list[str]:
    return [part for part in re.split(r"[、,，;；|/\s]+", _text(value)) if part]


def _period_key(period: str) -> str:
    text = _text(period)
    if not text or text.casefold() in UNKNOWN_TEXTS:
        return ""
    if "快照" in text or "取得日" in text:
        return "snapshot"
    if "混合口径" in text:
        return "mixed:" + text
    years = sorted(set(re.findall(r"(?:19|20)\d{2}", text)))
    if years:
        return "years:" + ",".join(years)
    return "period:" + text


def _period_phrase(period: str, metric: str) -> str:
    text = _text(period)
    if "累计" in metric:
        return "累计快照口径（不按本报告期间截断）"
    if "快照" in text or "取得日" in text:
        return "资料快照口径（非同一业务期间事件）"
    if "混合口径" in text:
        return "来源混合口径（须按各指标自身期间解读）"
    return f"来源期间「{text}」"


def _metric_caveat(metric: str) -> str:
    for token, caveat in METRIC_CAVEATS:
        if token in metric:
            return caveat
    return "来源字段的已观察值，不代表完整业务事实"


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left and not right:
        return 1.0
    union = left | right
    return len(left & right) / len(union) if union else 1.0


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


# ---------------------------------------------------------------------------
# Wire evidence index
# ---------------------------------------------------------------------------


class _EvidenceIndex:
    def __init__(self, evidence: Sequence[Mapping[str, Any]] | None):
        self.available = False
        self.by_id: dict[str, Mapping[str, Any]] = {}
        self.by_subject: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for record in evidence or []:
            if not isinstance(record, Mapping):
                continue
            subject_id = _text(record.get("subject_id") or record.get("entity_id"))
            if not subject_id:
                continue
            self.available = True
            evidence_id = _record_id(record)
            if evidence_id:
                self.by_id[evidence_id] = record
            self.by_subject[subject_id].append(record)

    def records(self, subject_id: str) -> list[Mapping[str, Any]]:
        return list(self.by_subject.get(subject_id, []))

    def records_for_field(self, subject_id: str, field: str) -> list[Mapping[str, Any]]:
        return [
            record
            for record in self.records(subject_id)
            if _field_matches(_text(record.get("source_field")), field)
        ]

    def records_for_fields(self, subject_id: str, fields: Sequence[str]) -> list[Mapping[str, Any]]:
        return [
            record
            for record in self.records(subject_id)
            if any(_field_matches(_text(record.get("source_field")), field) for field in fields)
        ]

    def record(self, evidence_id: str) -> Mapping[str, Any] | None:
        return self.by_id.get(evidence_id)


def _record_id(record: Mapping[str, Any]) -> str:
    return _text(record.get("evidence_id"))


def _record_subject(record: Mapping[str, Any]) -> str:
    return _text(record.get("subject_id") or record.get("entity_id"))


def _record_product(record: Mapping[str, Any]) -> str:
    return _text(record.get("product_id"))


def _record_status(record: Mapping[str, Any]) -> str:
    return _text(record.get("status")).casefold()


def _record_value(record: Mapping[str, Any]) -> Any:
    if "raw_value" in record:
        return record.get("raw_value")
    return record.get("display_value")


def _record_ids(records: Sequence[Mapping[str, Any]]) -> list[str]:
    return [evidence_id for record in records if (evidence_id := _record_id(record))]


def _status_allows(status: str, kind: str) -> bool:
    if not status:
        return True
    if status in {
        "error",
        "not_disclosed",
        "not_returned",
        "not_applicable",
        "not_queried",
        "truncated",
    }:
        return False
    if kind == "positive":
        return status in {"observed", "ok", "success"}
    if kind == "zero":
        return status in {"zero", "observed", "ok", "success"}
    return status in {"zero", "observed", "ok", "success"}


def _value_matches_record(record: Mapping[str, Any], value: str) -> bool:
    target = _normalised(value)
    if not target:
        return False
    raw = _record_value(record)
    labels = _labels(raw)
    if any(_normalised(label) == target for label in labels):
        return True
    # Industry profiles may carry a joined "门类 › 大类" label.  The evidence
    # record is one level; compare complete components, never raw substrings.
    for part in re.split(r"\s*(?:›|/|＞|>)\s*", _text(value)):
        if _normalised(part) and _normalised(part) == _normalised(_text(raw)):
            return True
    return False


def _first_value_evidence(
    index: _EvidenceIndex,
    subject_id: str,
    fields: Sequence[str],
    value: str | None = None,
    *,
    truth: bool | None = None,
) -> tuple[str, list[str]]:
    """Return one exact source field and its matching evidence ids.

    Field priority is explicit; the first field with a record that actually
    contains the value wins.  This avoids using a profile's blanket evidence
    list and avoids mixing unrelated products.
    """

    if not index.available:
        return "", []
    for field in fields:
        records = index.records_for_field(subject_id, field)
        if not records:
            continue
        if truth is not None:
            matched = [
                record
                for record in records
                if _yes_no(_record_value(record)) is truth
                and _status_allows(_record_status(record), "feature")
            ]
        elif value is not None:
            matched = [
                record
                for record in records
                if _value_matches_record(record, value)
                and _status_allows(_record_status(record), "feature")
            ]
        else:
            matched = [record for record in records if _status_allows(_record_status(record), "feature")]
        if matched:
            return field, sorted(set(_record_ids(matched)))
    return "", []


def _field_is_known(
    index: _EvidenceIndex,
    subject_id: str,
    fields: Sequence[str],
) -> tuple[bool, list[str]]:
    if not index.available:
        return False, []
    for field in fields:
        records = index.records_for_field(subject_id, field)
        usable = [record for record in records if _status_allows(_record_status(record), "feature")]
        if usable:
            return True, sorted(set(_record_ids(usable)))
    return False, []


def _keyword_status(index: _EvidenceIndex, subject_id: str) -> tuple[bool, list[str]]:
    if not index.available:
        return False, []
    records = index.records_for_fields(subject_id, KEYWORD_FIELDS)
    if not records:
        return False, []
    if any(_record_status(record) == "truncated" for record in records):
        return False, []
    usable = [record for record in records if _status_allows(_record_status(record), "feature")]
    if not usable:
        return False, []
    return True, sorted(set(_record_ids(usable)))


# ---------------------------------------------------------------------------
# Profile feature atoms
# ---------------------------------------------------------------------------


def _normalise_profiles(profiles: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in profiles or []:
        if not isinstance(item, Mapping):
            continue
        subject_id = _text(item.get("subject_id"))
        if not subject_id or subject_id in seen:
            continue
        seen.add(subject_id)
        industry = _clean_category(item.get("industry_l2")) or _clean_category(item.get("industry"))
        if not industry:
            industry = _clean_category(item.get("industry_l1"))
        if industry and re.search(r"\s*(?:›|/|＞|>)\s*", industry):
            parts = [part.strip() for part in re.split(r"\s*(?:›|/|＞|>)\s*", industry) if part.strip()]
            if parts:
                industry = parts[-1]
        keywords: list[str] = []
        for value in _as_text_list(item.get("keywords")) + _as_text_list(item.get("tags")):
            cleaned = _clean_category(value)
            if not cleaned or cleaned.casefold() in GENERIC_KEYWORDS:
                continue
            if len(cleaned) < 2 or len(cleaned) > 60:
                continue
            if cleaned not in keywords:
                keywords.append(cleaned)
        flags: dict[str, bool] = {}
        raw_flags = item.get("flags")
        if isinstance(raw_flags, Mapping):
            for key, value in raw_flags.items():
                flag = _yes_no(value)
                if flag is not None:
                    flags[_text(key)] = flag
        for key in QUALIFICATION_PROFILE_KEYS:
            if key in item:
                flag = _yes_no(item.get(key))
                if flag is not None:
                    flags[key] = flag
        # Accept wire-style flag names inside the flags mapping as well.
        for label, field, key in QUALIFICATION_FIELDS:
            if key in flags:
                continue
            for candidate in (key, field):
                if candidate in flags:
                    flag = _yes_no(flags[candidate])
                    if flag is not None:
                        flags[key] = flag
                    break
                if candidate in item and candidate != key:
                    flag = _yes_no(item.get(candidate))
                    if flag is not None:
                        flags[key] = flag
                    break
        complete = item.get("keywords_complete")
        keywords_complete: bool | None = bool(complete) if isinstance(complete, bool) else None
        age = _num(item.get("age_years"))
        rows.append(
            {
                "subject_id": subject_id,
                "industry": industry,
                "size": _clean_category(item.get("size")),
                "province": _clean_category(item.get("province")),
                "city": _clean_category(item.get("city")),
                "found_time": _text(item.get("found_time")),
                "found_year": _as_int(item.get("found_year")),
                "as_of": _text(item.get("as_of")),
                "age_years": age if age is not None and age >= 0 else None,
                "keywords": keywords,
                "keywords_complete": keywords_complete,
                "flags": flags,
            }
        )
    return rows


def _as_text_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("[") or text.startswith("{"):
            return _labels(text)
        return [text]
    if isinstance(value, (list, tuple, set)):
        result: list[str] = []
        for item in value:
            text = _text(item)
            if text and text not in result:
                result.append(text)
        return result
    return []


def _global_as_of(rows: Sequence[Mapping[str, Any]], index: _EvidenceIndex) -> date | None:
    dates: list[date] = []
    for row in rows:
        parsed = _parse_date(row.get("as_of"))
        if parsed:
            dates.append(parsed)
    if not dates and index.available:
        for records in index.by_subject.values():
            for record in records:
                parsed = _parse_date(record.get("acquired_at"))
                if parsed:
                    dates.append(parsed)
    return max(dates) if dates else None


def _age_bucket(years: float | None) -> str:
    if years is None or years < 0:
        return ""
    if years <= 3:
        return "0–3年"
    if years <= 10:
        return "4–10年"
    return "11年以上"


def _age_years(row: Mapping[str, Any], as_of: date | None) -> float | None:
    age = _num(row.get("age_years"))
    if age is not None and age >= 0:
        return age
    if as_of is None:
        return None
    found = _parse_date(row.get("found_time"))
    if found:
        if found > as_of:
            return None
        return (as_of - found).days / 365.25
    found_year = _as_int(row.get("found_year"))
    if found_year is not None and 1800 <= found_year <= as_of.year:
        return float(as_of.year - found_year)
    return None


def _choose_geography(rows: Sequence[Mapping[str, Any]]) -> str:
    city_values = {row.get("city") for row in rows if row.get("city")}
    city_count = sum(1 for row in rows if row.get("city"))
    province_count = sum(1 for row in rows if row.get("province"))
    # Use one geographic level only.  Prefer city when the roster actually
    # contains a usable city distribution; otherwise fall back to province.
    if city_count / max(len(rows), 1) >= 0.80 and len(city_values) >= 2:
        return "city"
    if province_count / max(len(rows), 1) >= 0.60:
        return "province"
    if city_count:
        return "city"
    if province_count:
        return "province"
    return ""


def _qualification_status(
    row: Mapping[str, Any],
    index: _EvidenceIndex,
) -> dict[str, tuple[bool | None, list[str]]]:
    result: dict[str, tuple[bool | None, list[str]]] = {}
    for label, field, key in QUALIFICATION_FIELDS:
        profile_value = row.get("flags", {}).get(key)
        records = index.records_for_field(row["subject_id"], field) if index.available else []
        true_records = [
            record
            for record in records
            if _yes_no(_record_value(record)) is True
            and _status_allows(_record_status(record), "feature")
        ]
        if true_records:
            result[label] = (True, sorted(set(_record_ids(true_records))))
            continue
        false_records = [
            record
            for record in records
            if _yes_no(_record_value(record)) is False
            and _status_allows(_record_status(record), "feature")
        ]
        if false_records:
            result[label] = (False, sorted(set(_record_ids(false_records))))
            continue
        if profile_value is not None:
            result[label] = (profile_value, [])
        else:
            result[label] = (None, [])
    return result


def _build_atoms(
    rows: Sequence[Mapping[str, Any]],
    index: _EvidenceIndex,
    as_of: date | None,
) -> dict[tuple[str, str], dict[str, Any]]:
    atoms: dict[tuple[str, str], dict[str, Any]] = {}
    dimension_known: dict[str, set[str]] = defaultdict(set)
    qualification_known: dict[str, set[str]] = defaultdict(set)
    geography_field = _choose_geography(rows)
    geo_fields = PROVINCE_FIELDS if geography_field == "province" else CITY_FIELDS

    def add_atom(
        family: str,
        value: str,
        subject_id: str,
        *,
        source_field: str = "",
        evidence_ids: Sequence[str] = (),
    ) -> None:
        cleaned = _clean_category(value)
        if not cleaned:
            return
        key = (family, cleaned)
        atom = atoms.setdefault(
            key,
            {
                "family": family,
                "value": cleaned,
                "subjects": set(),
                "known": set(),
                "evidence": {},
                "source_fields": set(),
            },
        )
        atom["subjects"].add(subject_id)
        if source_field:
            atom["source_fields"].add(source_field)
        if evidence_ids:
            atom["evidence"].setdefault(subject_id, []).extend(evidence_ids)

    for row in rows:
        subject_id = row["subject_id"]
        industry = row.get("industry") or ""
        if industry:
            field, ids = _first_value_evidence(index, subject_id, INDUSTRY_FIELDS, industry)
            known, _known_ids = _field_is_known(index, subject_id, INDUSTRY_FIELDS)
            add_atom(
                "industry",
                industry,
                subject_id,
                source_field=field or INDUSTRY_FIELDS[0],
                evidence_ids=ids,
            )
            if known or not index.available:
                dimension_known["industry"].add(subject_id)
        size = row.get("size") or ""
        if size:
            fields = SIZE_FIELDS
            field, ids = _first_value_evidence(index, subject_id, fields, size)
            known, _known_ids = _field_is_known(index, subject_id, fields)
            add_atom(
                "size",
                size,
                subject_id,
                source_field=field or SIZE_FIELDS[0],
                evidence_ids=ids,
            )
            if known or not index.available:
                dimension_known["size"].add(subject_id)
        geo_value = row.get(geography_field) if geography_field else ""
        if geography_field and geo_value:
            fields = geo_fields
            field, ids = _first_value_evidence(index, subject_id, fields, geo_value)
            known, _known_ids = _field_is_known(index, subject_id, fields)
            add_atom(
                "geography",
                geo_value,
                subject_id,
                source_field=field or fields[0],
                evidence_ids=ids,
            )
            if known or not index.available:
                dimension_known["geography"].add(subject_id)
        age_value = _age_bucket(_age_years(row, as_of))
        if age_value:
            field, ids = _first_value_evidence(index, subject_id, FOUND_TIME_FIELDS)
            known, _known_ids = _field_is_known(index, subject_id, FOUND_TIME_FIELDS)
            add_atom(
                "age",
                age_value,
                subject_id,
                source_field=field or FOUND_TIME_FIELDS[0],
                evidence_ids=ids,
            )
            if known or not index.available:
                dimension_known["age"].add(subject_id)
        # Source keywords come from the profile projection when present and
        # are supplemented with individually parsed tag evidence.  The union
        # only adds observed labels; it never turns an empty list into a no.
        keyword_values = list(row.get("keywords") or [])
        if index.available:
            for record in index.records_for_fields(subject_id, KEYWORD_FIELDS):
                if _record_status(record) == "truncated":
                    continue
                for label in _labels(_record_value(record)):
                    cleaned = _clean_category(label)
                    if (
                        cleaned
                        and len(cleaned) >= 2
                        and len(cleaned) <= 60
                        and cleaned.casefold() not in GENERIC_KEYWORDS
                        and cleaned not in keyword_values
                    ):
                        keyword_values.append(cleaned)
        keyword_known, _keyword_known_ids = _keyword_status(index, subject_id)
        if row.get("keywords_complete") is False and not index.available:
            keyword_known = False
        for keyword in keyword_values:
            field, ids = _first_value_evidence(index, subject_id, KEYWORD_FIELDS, keyword)
            add_atom(
                "keyword",
                keyword,
                subject_id,
                source_field=field or KEYWORD_FIELDS[0],
                evidence_ids=ids,
            )
        if keyword_known or not index.available:
            dimension_known["keyword"].add(subject_id)
        qualification_status = _qualification_status(row, index)
        for label, (present, ids) in qualification_status.items():
            if present is not True:
                continue
            field = next(field for name, field, _key in QUALIFICATION_FIELDS if name == label)
            add_atom(
                "qualification",
                label,
                subject_id,
                source_field=field,
                evidence_ids=ids,
            )
            if not index.available or ids:
                qualification_known[label].add(subject_id)
        # Explicit false qualifications are known non-hits for profile pairs.
        for label, (present, ids) in qualification_status.items():
            if present is None:
                continue
            if present is False:
                key = ("qualification", label)
                atom = atoms.setdefault(
                    key,
                    {
                        "family": "qualification",
                        "value": label,
                        "subjects": set(),
                        "known": set(),
                        "evidence": {},
                        "source_fields": set(),
                    },
                )
                field = next(field for name, field, _key in QUALIFICATION_FIELDS if name == label)
                atom["source_fields"].add(field)
            if not index.available or ids:
                qualification_known[label].add(subject_id)

    for atom in atoms.values():
        atom["evidence"] = {
            subject_id: sorted(set(ids))
            for subject_id, ids in atom["evidence"].items()
            if ids
        }
        if atom["family"] == "qualification":
            atom["known"] = set(qualification_known.get(atom["value"], set()))
        else:
            atom["known"] = set(dimension_known.get(atom["family"], set()))
    return atoms


# ---------------------------------------------------------------------------
# Topic metric facets
# ---------------------------------------------------------------------------


def _topic_key(row: Mapping[str, Any]) -> str:
    raw = _text(row.get("topic_raw")) or _text(row.get("topic"))
    if raw in TOPIC_LABEL_TO_KEY:
        return TOPIC_LABEL_TO_KEY[raw]
    if raw in DEEP_TOPICS or raw in BASE_TOPICS:
        return raw
    if raw.casefold() in TOPIC_LABEL_TO_KEY:
        return TOPIC_LABEL_TO_KEY[raw.casefold()]
    return ""


def _metric_allowed(metric: str) -> bool:
    text = _text(metric)
    if not text or "·" in text:
        return False
    return not any(token in text for token in METRIC_BAD_TOKENS)


def _metric_status(
    value: Any,
    unit: str,
    h_value: int | None,
) -> str:
    if isinstance(value, str) and value.strip().casefold() in {"true", "false"}:
        value = value.strip().casefold() == "true"
    if isinstance(value, bool):
        if h_value == 1 and not value:
            return "unknown"
        if h_value == 0 and value:
            return "unknown"
        return "positive" if value else "zero"
    if isinstance(value, (list, tuple, dict, set)):
        return "unknown"
    number = _num(value)
    if number is None:
        return "unknown"
    if h_value is not None:
        if h_value == 1 and number <= 0:
            return "unknown"
        if h_value == 0 and number > 0:
            return "unknown"
    if number > 0:
        return "positive" if unit else "unknown"
    if number == 0:
        return "zero" if unit else "unknown"
    return "unknown"


def _validate_metric_evidence(
    index: _EvidenceIndex,
    row: Mapping[str, Any],
    subject_id: str,
    evidence_ids: Sequence[str],
    status: str,
) -> list[str]:
    if not index.available:
        return list(dict.fromkeys(evidence_ids))
    product_id = _text(row.get("product_id"))
    fields = _split_fields(row.get("source_field"))
    valid: list[str] = []
    for evidence_id in evidence_ids:
        record = index.record(evidence_id)
        if record is None or _record_subject(record) != subject_id:
            continue
        if product_id and _record_product(record) and _record_product(record) != product_id:
            continue
        if not _status_allows(_record_status(record), status):
            continue
        if fields and not any(_field_matches(_text(record.get("source_field")), field) for field in fields):
            continue
        raw = _record_value(record)
        if isinstance(raw, bool):
            if status == "positive" and not raw:
                continue
            if status == "zero" and raw:
                continue
        number = _num(raw)
        if number is not None:
            if status == "positive" and number <= 0:
                continue
            if status == "zero" and number > 0:
                continue
        valid.append(evidence_id)
    return sorted(set(valid))


def _build_facets(
    subject_ids: set[str],
    topic_rows: Sequence[Mapping[str, Any]] | None,
    index: _EvidenceIndex,
) -> dict[tuple[str, str, str, str], dict[str, Any]]:
    facets: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for row in topic_rows or []:
        if not isinstance(row, Mapping):
            continue
        subject_id = _text(row.get("subject_id"))
        if not subject_id or subject_id not in subject_ids:
            continue
        if _text(row.get("row_kind")) not in {"subject", ""}:
            continue
        topic = _topic_key(row)
        if topic not in DEEP_TOPICS or topic in EXCLUDED_TOPICS:
            continue
        metric = _text(row.get("metric"))
        if not _metric_allowed(metric):
            continue
        value = row.get("_value_raw") if "_value_raw" in row else row.get("value")
        unit = _clean_unit(row.get("unit"))
        textual_bool = isinstance(value, str) and value.strip().casefold() in {"true", "false"}
        if not unit and not isinstance(value, bool) and not textual_bool:
            continue
        period = _text(row.get("period"))
        period_key = _period_key(period)
        if not period_key:
            continue
        h_value = _as_int(row.get("H"))
        status = _metric_status(value, unit, h_value)
        if status == "unknown":
            continue
        evidence_ids = _as_text_list(row.get("evidence_ids"))
        if not evidence_ids:
            continue
        validated = _validate_metric_evidence(index, row, subject_id, evidence_ids, status)
        if index.available and not validated:
            continue
        evidence_ids = validated or evidence_ids
        key = (topic, metric, unit, period_key)
        facet = facets.setdefault(
            key,
            {
                "topic": topic,
                "metric": metric,
                "unit": unit,
                "period": period,
                "period_key": period_key,
                "source_fields": set(),
                "status": {},
                "evidence": {},
            },
        )
        if period < facet["period"]:
            facet["period"] = period
        source_fields = _split_fields(row.get("source_field"))
        facet["source_fields"].update(source_fields)
        prior = facet["status"].get(subject_id)
        if prior is None:
            facet["status"][subject_id] = status
            facet["evidence"][subject_id] = sorted(set(evidence_ids))
        elif prior != status:
            facet["status"][subject_id] = "conflict"
            facet["evidence"][subject_id] = []
    for facet in facets.values():
        facet["positive"] = {
            subject_id for subject_id, status in facet["status"].items() if status == "positive"
        }
        facet["known"] = {
            subject_id
            for subject_id, status in facet["status"].items()
            if status in {"positive", "zero"}
        }
    return facets


# ---------------------------------------------------------------------------
# Candidate construction
# ---------------------------------------------------------------------------


def _rate(h_value: int, k_value: int) -> float | None:
    return h_value / k_value if k_value else None


def _contrast(
    h_value: int,
    k_value: int,
    rest_h: int,
    rest_k: int,
) -> bool:
    if h_value < MIN_H or k_value < MIN_K or rest_k < MIN_REST_KNOWN:
        return False
    cohort_rate = _rate(h_value, k_value)
    rest_rate = _rate(rest_h, rest_k)
    if cohort_rate is None or rest_rate is None:
        return False
    difference = cohort_rate - rest_rate
    if difference < MIN_RATE_DIFF:
        return False
    if rest_rate > 0 and cohort_rate / rest_rate < MIN_LIFT:
        return False
    if rest_rate == 0 and h_value < MIN_H:
        return False
    return True


def _candidate_metrics(
    cohort: set[str],
    positive: set[str],
    known: set[str],
    all_subjects: set[str],
    *,
    min_coverage: float,
) -> dict[str, Any] | None:
    n_value = len(cohort)
    if n_value < MIN_COHORT:
        return None
    if n_value > max(MIN_COHORT, int(math.ceil(len(all_subjects) * MAX_COHORT_SHARE))):
        return None
    rest = all_subjects - cohort
    if len(rest) < MIN_COHORT:
        return None
    h_set = cohort & positive
    k_set = cohort & known
    h_value = len(h_set)
    k_value = len(k_set)
    if k_value and k_value / n_value < min_coverage:
        return None
    if h_value < MIN_H or k_value < MIN_K:
        return None
    rest_known = rest & known
    rest_h_set = rest_known & positive
    rest_h = len(rest_h_set)
    rest_k = len(rest_known)
    if rest_k < MIN_REST_KNOWN:
        return None
    if not _contrast(h_value, k_value, rest_h, rest_k):
        return None
    return {
        "n": n_value,
        "total_n": len(all_subjects),
        "h": h_value,
        "k": k_value,
        "positive_set": h_set,
        "known_set": k_set,
        "rest_n": len(rest),
        "rest_h": rest_h,
        "rest_k": rest_k,
    }


def _support_metrics(
    cohort: set[str],
    positive: set[str],
    known: set[str],
    all_subjects: set[str],
) -> dict[str, Any] | None:
    """Evidence-only support for sources that never publish explicit zeros.

    This is intentionally weaker than a comparative pattern: it requires
    repeated exact positive subjects, but does not require a negative rest
    group.  The formatter suppresses percentages when the source did not
    disclose explicit zeros.
    """

    n_value = len(cohort)
    if n_value < MIN_COHORT:
        return None
    if n_value > max(MIN_COHORT, int(math.ceil(len(all_subjects) * MAX_COHORT_SHARE))):
        return None
    if len(all_subjects - cohort) < 1:
        return None
    h_set = cohort & positive
    k_set = cohort & known
    h_value = len(h_set)
    k_value = len(k_set)
    if h_value < MIN_SUPPORT_H or k_value < MIN_SUPPORT_H:
        return None
    if k_value / n_value < MIN_SUPPORT_COVERAGE:
        return None
    rest = all_subjects - cohort
    rest_known = rest & known
    return {
        "n": n_value,
        "total_n": len(all_subjects),
        "h": h_value,
        "k": k_value,
        "positive_set": h_set,
        "known_set": k_set,
        "rest_n": len(rest),
        "rest_h": len(rest_known & positive),
        "rest_k": len(rest_known),
    }


def _feature_key(features: Sequence[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(features, key=lambda item: (FAMILY_ORDER.get(item[0], 99), item[1])))


def _facet_identity(facet: Mapping[str, Any]) -> tuple[str, str, str, str]:
    return (
        _text(facet.get("topic")),
        _text(facet.get("metric")),
        _text(facet.get("unit")),
        _text(facet.get("period_key")),
    )


def _deep_candidate(
    facet: Mapping[str, Any],
    features: Sequence[tuple[str, str]],
    cohort: set[str],
    all_subjects: set[str],
    atoms: Mapping[tuple[str, str], Mapping[str, Any]],
) -> dict[str, Any] | None:
    mode = "comparative"
    metrics = _candidate_metrics(
        cohort,
        facet["positive"],
        facet["known"],
        all_subjects,
        min_coverage=MIN_COVERAGE,
    )
    if metrics is None:
        mode = "support"
        metrics = _support_metrics(
            cohort,
            facet["positive"],
            facet["known"],
            all_subjects,
        )
    if metrics is None:
        return None
    feature_evidence: dict[str, list[str]] = {}
    for subject_id in metrics["positive_set"]:
        ids: list[str] = []
        for family, value in features:
            atom = atoms.get((family, value)) or {}
            ids.extend(atom.get("evidence", {}).get(subject_id) or [])
        if ids:
            feature_evidence[subject_id] = sorted(set(ids))
    return {
        "kind": "deep",
        "mode": mode,
        "zero_count": max(0, metrics["k"] - metrics["h"]),
        "topics": {facet["topic"]},
        "topic": facet["topic"],
        "metric": facet["metric"],
        "unit": facet["unit"],
        "period": facet["period"],
        "period_key": facet["period_key"],
        "source_fields": set(facet["source_fields"]),
        "features": _feature_key(features),
        "families": {family for family, _value in features},
        "subject_set": cohort,
        "positive_set": metrics["positive_set"],
        "known_set": metrics["known_set"],
        "n": metrics["n"],
        "total_n": metrics["total_n"],
        "h": metrics["h"],
        "k": metrics["k"],
        "rest_n": metrics["rest_n"],
        "rest_h": metrics["rest_h"],
        "rest_k": metrics["rest_k"],
        "metric_evidence": {
            subject_id: list(facet["evidence"].get(subject_id) or [])
            for subject_id in metrics["positive_set"]
        },
        "feature_evidence": feature_evidence,
        "facet_key": (
            "deep",
            facet["topic"],
            facet["metric"],
            facet["unit"],
            facet["period_key"],
            _feature_key(features),
        ),
    }


def _base_candidate(
    atom_a: Mapping[str, Any],
    atom_b: Mapping[str, Any],
    all_subjects: set[str],
) -> dict[str, Any] | None:
    cohort = set(atom_a["subjects"])
    b_positive = {
        subject_id
        for subject_id in atom_b["subjects"]
        if (atom_b.get("evidence", {}).get(subject_id) or [])
    }
    b_known = {
        subject_id
        for subject_id in atom_b["known"]
        if subject_id in b_positive or subject_id not in atom_b["subjects"]
    }
    metrics = _candidate_metrics(
        cohort,
        b_positive,
        b_known,
        all_subjects,
        min_coverage=MIN_PAIR_COVERAGE,
    )
    if metrics is None:
        return None
    # A profile-only pattern must be traceable on both axes for every hit.
    evidence_by_subject: dict[str, list[str]] = {}
    h_subjects: set[str] = set()
    for subject_id in metrics["positive_set"]:
        a_ids = atom_a.get("evidence", {}).get(subject_id) or []
        b_ids = atom_b.get("evidence", {}).get(subject_id) or []
        if not a_ids or not b_ids:
            continue
        evidence_by_subject[subject_id] = sorted(set(list(a_ids) + list(b_ids)))
        h_subjects.add(subject_id)
    h_value = len(h_subjects)
    k_subjects = {
        subject_id
        for subject_id in metrics["known_set"]
        if atom_a.get("evidence", {}).get(subject_id)
    }
    k_value = len(k_subjects)
    if h_value < MIN_H or k_value < MIN_K:
        return None
    if not _contrast(h_value, k_value, metrics["rest_h"], metrics["rest_k"]):
        return None
    features = ((atom_a["family"], atom_a["value"]), (atom_b["family"], atom_b["value"]))
    return {
        "kind": "profile",
        "mode": "comparative",
        "zero_count": max(0, k_value - h_value),
        "topics": set(),
        "topic": "",
        "metric": "",
        "unit": "",
        "period": "",
        "period_key": "",
        "source_fields": set(atom_a.get("source_fields") or set())
        | set(atom_b.get("source_fields") or set()),
        "features": _feature_key(features),
        "population_features": ((atom_a["family"], atom_a["value"]),),
        "asserted_feature": (atom_b["family"], atom_b["value"]),
        "families": {atom_a["family"], atom_b["family"]},
        "subject_set": cohort,
        "positive_set": h_subjects,
        "known_set": k_subjects,
        "n": metrics["n"],
        "total_n": metrics["total_n"],
        "h": h_value,
        "k": k_value,
        "rest_n": metrics["rest_n"],
        "rest_h": metrics["rest_h"],
        "rest_k": metrics["rest_k"],
        "metric_evidence": {},
        "feature_evidence": evidence_by_subject,
        "facet_key": (
            "profile",
            atom_a["family"],
            atom_a["value"],
            atom_b["family"],
            atom_b["value"],
        ),
    }


def _deep_pair_candidate(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    all_subjects: set[str],
) -> dict[str, Any] | None:
    if left["topic"] == right["topic"]:
        return None
    if not _periods_compatible(left, right):
        return None
    left_family = _metric_family(left["metric"])
    right_family = _metric_family(right["metric"])
    if left_family == right_family:
        return None
    if _taxonomy_overlap(left["metric"], right["metric"]):
        return None

    orientation_candidates: list[dict[str, Any]] = []
    for condition, asserted in ((left, right), (right, left)):
        cohort = set(condition["positive"])
        if len(cohort) < MIN_COHORT:
            continue
        if len(cohort) > max(MIN_COHORT, int(math.ceil(len(all_subjects) * MAX_COHORT_SHARE))):
            continue
        known_set = cohort & asserted["known"]
        positive_set = known_set & asserted["positive"]
        h_value = len(positive_set)
        k_value = len(known_set)
        if not k_value:
            continue
        coverage = k_value / len(cohort)
        rest = all_subjects - cohort
        negative_condition = condition["known"] - condition["positive"]
        rest_known = rest & negative_condition & asserted["known"]
        rest_h = len(rest_known & asserted["positive"])
        rest_k = len(rest_known)
        mode = "support"
        if (
            coverage >= MIN_COVERAGE
            and rest_k >= MIN_REST_KNOWN
            and h_value >= MIN_H
            and k_value >= MIN_K
            and _contrast(h_value, k_value, rest_h, rest_k)
        ):
            mode = "comparative"
        elif not (
            h_value >= MIN_SUPPORT_H
            and k_value >= MIN_SUPPORT_H
            and coverage >= MIN_SUPPORT_COVERAGE
        ):
            continue
        metric_evidence: dict[str, list[str]] = {}
        for subject_id in positive_set:
            ids = list(condition["evidence"].get(subject_id) or [])
            ids.extend(asserted["evidence"].get(subject_id) or [])
            if ids:
                metric_evidence[subject_id] = sorted(set(ids))
        orientation_candidates.append(
            {
                "kind": "deep_pair",
                "mode": mode,
                "zero_count": max(0, k_value - h_value),
                "topics": {condition["topic"], asserted["topic"]},
                "topic": "",
                "condition_topic": condition["topic"],
                "condition_metric": condition["metric"],
                "condition_unit": condition["unit"],
                "condition_period": condition["period"],
                "condition_period_key": condition["period_key"],
                "asserted_topic": asserted["topic"],
                "asserted_metric": asserted["metric"],
                "asserted_unit": asserted["unit"],
                "asserted_period": asserted["period"],
                "asserted_period_key": asserted["period_key"],
                "metric_a": condition["metric"],
                "metric_b": asserted["metric"],
                "unit_a": condition["unit"],
                "unit_b": asserted["unit"],
                "period_a": condition["period"],
                "period_b": asserted["period"],
                "source_fields": set(condition["source_fields"])
                | set(asserted["source_fields"]),
                "features": (),
                "families": set(),
                "subject_set": cohort,
                "positive_set": positive_set,
                "known_set": known_set,
                "n": len(cohort),
                "total_n": len(all_subjects),
                "h": h_value,
                "k": k_value,
                "rest_n": len(rest),
                "rest_h": rest_h,
                "rest_k": rest_k,
                "metric_evidence": metric_evidence,
                "feature_evidence": {},
                "facet_key": (
                    "deep_pair",
                    tuple(sorted((_facet_identity(left), _facet_identity(right)))),
                ),
            }
        )
    if not orientation_candidates:
        return None
    orientation_candidates.sort(
        key=lambda item: (
            -int(item["mode"] == "comparative"),
            -(item["h"] / item["k"]),
            -item["h"],
            -item["k"],
            item["condition_topic"],
            item["condition_metric"],
        )
    )
    return orientation_candidates[0]


def _deep_pair_candidates(
    facets: Mapping[tuple[str, str, str, str], Mapping[str, Any]],
    all_subjects: set[str],
    context: Mapping[str, Any],
) -> list[dict[str, Any]]:
    useful = [
        facet
        for facet in facets.values()
        if len(facet["positive"]) >= MIN_H and len(facet["known"]) >= MIN_K
    ]
    useful.sort(key=lambda item: (item["topic"], item["metric"], item["unit"], item["period_key"]))
    candidates: list[dict[str, Any]] = []
    for index, left in enumerate(useful):
        for right in useful[index + 1 :]:
            if left["topic"] == right["topic"]:
                continue
            if not _deep_pair_grounded(left, right, context):
                continue
            candidate = _deep_pair_candidate(left, right, all_subjects)
            if candidate is not None:
                candidates.append(candidate)
    candidates.sort(
        key=lambda item: (
            -int(item["mode"] == "comparative"),
            -(item["h"] / item["k"]),
            -item["h"],
            item["facet_key"],
        )
    )
    return candidates[:MAX_DEEP_PAIR_CANDIDATES]


def _deep_candidates_from_facets(
    facets: Mapping[tuple[str, str, str, str], Mapping[str, Any]],
    atoms: Mapping[tuple[str, str], Mapping[str, Any]],
    all_subjects: set[str],
    context: Mapping[str, Any],
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for facet in facets.values():
        positive = facet["positive"]
        known = facet["known"]
        if len(positive) < MIN_H or len(known) < MIN_K:
            continue
        facet_candidates: list[dict[str, Any]] = []
        promising_by_family: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for atom in atoms.values():
            cohort = atom["subjects"]
            if len(cohort) < MIN_COHORT:
                continue
            h_value = len(cohort & positive)
            k_value = len(cohort & known)
            if h_value < MIN_H or k_value < MIN_K:
                continue
            promising_by_family[atom["family"]].append(atom)
            single = _deep_candidate(facet, ((atom["family"], atom["value"]),), set(cohort), all_subjects, atoms)
            if (
                single is not None
                and _deep_candidate_grounded(single, context)
                and _support_candidate_allowed(single, context)
            ):
                facet_candidates.append(single)
        top_atoms: list[Mapping[str, Any]] = []
        for family in sorted(promising_by_family):
            values = promising_by_family[family]
            values.sort(
                key=lambda atom: (
                    -len(atom["subjects"] & positive),
                    -len(atom["subjects"] & known),
                    len(atom["subjects"]),
                    atom["value"],
                )
            )
            top_atoms.extend(values[:MAX_ATOMS_PER_FAMILY])
        top_atoms.sort(key=lambda atom: (FAMILY_ORDER.get(atom["family"], 99), atom["value"]))
        for index, atom_a in enumerate(top_atoms):
            for atom_b in top_atoms[index + 1 :]:
                if atom_a["family"] == atom_b["family"]:
                    continue
                if {atom_a["family"], atom_b["family"]} == {"geography", "size"}:
                    continue
                if _jaccard(set(atom_a["subjects"]), set(atom_b["subjects"])) >= 0.90:
                    continue
                cohort = set(atom_a["subjects"]) & set(atom_b["subjects"])
                if len(cohort) < MIN_COHORT:
                    continue
                features = (
                    (atom_a["family"], atom_a["value"]),
                    (atom_b["family"], atom_b["value"]),
                )
                pair = _deep_candidate(facet, features, cohort, all_subjects, atoms)
                if (
                    pair is not None
                    and _deep_candidate_grounded(pair, context)
                    and _support_candidate_allowed(pair, context)
                ):
                    facet_candidates.append(pair)
        facet_candidates.sort(
            key=lambda item: (
                -int(item.get("mode") == "comparative"),
                -(
                    (item["h"] / item["k"]) - (item["rest_h"] / item["rest_k"])
                    if item.get("mode") == "comparative" and item["rest_k"]
                    else 0.0
                ),
                -item["h"],
                -(item["k"] / item["n"]),
                _candidate_title(item),
                item["facet_key"],
                tuple(sorted(item["subject_set"])),
            )
        )
        candidates.extend(facet_candidates[:MAX_CANDIDATES_PER_FACET])
    return candidates


def _base_candidates(
    atoms: Mapping[tuple[str, str], Mapping[str, Any]],
    all_subjects: set[str],
    context: Mapping[str, Any],
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    items = list(atoms.values())
    # Keep the pair search data-driven but bounded by actual support.  All
    # values present in the roster remain eligible up to the family cap.
    by_family: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for atom in items:
        by_family[atom["family"]].append(atom)
    selected: list[Mapping[str, Any]] = []
    caps = {"industry": 24, "size": 12, "geography": 16, "age": 6, "keyword": 48, "qualification": 12}
    for family in sorted(by_family):
        values = by_family[family]
        values.sort(key=lambda atom: (-len(atom["subjects"]), atom["value"]))
        selected.extend(values[: caps.get(family, 12)])
    selected.sort(key=lambda atom: (FAMILY_ORDER.get(atom["family"], 99), atom["value"]))
    for index, left in enumerate(selected):
        for right in selected[index + 1 :]:
            if left["family"] == right["family"]:
                continue
            families = {left["family"], right["family"]}
            if families == {"geography", "size"}:
                continue
            if not (families & HIGH_INFORMATION_FAMILIES):
                continue
            if not _profile_pair_grounded(left, right, context):
                continue
            if _jaccard(set(left["subjects"]), set(right["subjects"])) >= 0.85:
                continue
            if len(set(left["subjects"]) & set(right["subjects"])) < MIN_H:
                continue
            atom_a, atom_b = _orient_pair(left, right)
            candidate = _base_candidate(atom_a, atom_b, all_subjects)
            if candidate is not None:
                candidates.append(candidate)
    return candidates


def _orient_pair(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    left_high = left["family"] in HIGH_INFORMATION_FAMILIES
    right_high = right["family"] in HIGH_INFORMATION_FAMILIES
    if left_high and not right_high:
        return right, left
    if right_high and not left_high:
        return left, right
    # Both high information or both non-high: use the larger population as
    # the denominator, with a deterministic family/value tie-break.
    left_size = len(left["subjects"])
    right_size = len(right["subjects"])
    if left_size > right_size:
        return left, right
    if right_size > left_size:
        return right, left
    return (left, right) if (FAMILY_ORDER.get(left["family"], 99), left["value"]) <= (
        FAMILY_ORDER.get(right["family"], 99),
        right["value"],
    ) else (right, left)


# ---------------------------------------------------------------------------
# Ranking and formatting
# ---------------------------------------------------------------------------


def _normalise_interests(interests: Sequence[Any] | None) -> dict[str, Any]:
    topic_positions: dict[str, int] = {}
    family_positions: dict[str, int] = {}
    terms: list[str] = []
    if interests is None:
        interests = []
    if isinstance(interests, str):
        raw_values = [interests]
    else:
        raw_values = list(interests)
    for index, raw in enumerate(raw_values):
        text = _text(raw).strip()
        if not text:
            continue
        text = text.replace("：", ":")
        if ":" in text:
            prefix, value = text.split(":", 1)
            prefix = prefix.strip().casefold()
            value = value.strip()
        else:
            prefix, value = "", text
        if prefix == "term":
            anchor = _normalised(value)
            if len(anchor) >= 2 and anchor not in GENERIC_KEYWORDS and anchor not in terms:
                terms.append(anchor)
            continue
        if prefix == "topic" or (not prefix and (value in TOPIC_LABEL_TO_KEY or value in DEEP_TOPICS | BASE_TOPICS)):
            topic = _topic_key({"topic_raw": value, "topic": value})
            if topic and topic not in topic_positions:
                topic_positions[topic] = index
            continue
        family = prefix or value.casefold()
        if family in FAMILY_LABELS and family not in family_positions:
            family_positions[family] = index
    return {"topics": topic_positions, "families": family_positions, "terms": terms}


def _term_matches(terms: Sequence[str], *values: Any) -> bool:
    if not terms:
        return False
    normalised_values = [_normalised(value) for value in values if _text(value)]
    return any(
        term in normalised_value
        for term in terms
        for normalised_value in normalised_values
        if normalised_value
    )


def _candidate_topics(candidate: Mapping[str, Any]) -> set[str]:
    topics = set(candidate.get("topics") or ())
    if candidate.get("topic"):
        topics.add(str(candidate["topic"]))
    return topics


def _deep_candidate_grounded(candidate: Mapping[str, Any], context: Mapping[str, Any]) -> bool:
    topics = _candidate_topics(candidate)
    if topics & set(context["topics"]):
        return True
    if not context.get("terms"):
        return False
    values: list[Any] = []
    values.extend(value for family, value in candidate.get("features") or ())
    if candidate.get("metric"):
        values.append(candidate["metric"])
    values.extend(TOPIC_KEY_TO_LABEL.get(topic, topic) for topic in topics)
    return _term_matches(context["terms"], *values)


def _support_candidate_allowed(candidate: Mapping[str, Any], context: Mapping[str, Any]) -> bool:
    if candidate.get("mode") != "support":
        return True
    if candidate.get("kind") == "deep_pair":
        return True
    if candidate.get("kind") == "deep" and len(candidate.get("features") or ()) > 1:
        # With positives only, slicing the same fact by another profile field
        # cannot show additional discrimination. Keep the simpler observation.
        return False
    families = set(candidate.get("families") or ())
    terms: Sequence[str] = context.get("terms") or ()
    feature_values = [value for _family, value in candidate.get("features") or ()]
    if terms and _term_matches(terms, *feature_values):
        return True
    # Without a comparative rest group, a generic industry/size/geography/
    # keyword cohort would just restate the baseline.  Qualification and age
    # are specific discriminators; a keyword needs the router's literal term
    # anchor to avoid publishing incidental taxonomy.
    if families & {"qualification", "age"}:
        return True
    if "keyword" in families:
        keyword_values = [
            value for family, value in candidate.get("features") or () if family == "keyword"
        ]
        return bool(terms and _term_matches(terms, *keyword_values))
    return False


def _profile_pair_grounded(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    context: Mapping[str, Any],
) -> bool:
    terms: Sequence[str] = context.get("terms") or ()
    if not terms:
        return False
    high_values = [
        atom["value"]
        for atom in (left, right)
        if atom["family"] in HIGH_INFORMATION_FAMILIES
    ]
    # A generic industry must not be enough to make a pair look business-
    # relevant.  The router's term must anchor the specific keyword/
    # qualification side of the pair.
    if not _term_matches(terms, *high_values):
        return False
    families = {left["family"], right["family"]}
    if "keyword" in families and _taxonomy_overlap(left["value"], right["value"]):
        return False
    return True


def _longest_common_substring(left: str, right: str) -> int:
    if not left or not right:
        return 0
    previous = [0] * (len(right) + 1)
    best = 0
    for left_char in left:
        current = [0] * (len(right) + 1)
        for index, right_char in enumerate(right, start=1):
            if left_char == right_char:
                current[index] = previous[index - 1] + 1
                if current[index] > best:
                    best = current[index]
        previous = current
    return best


def _taxonomy_overlap(left: str, right: str) -> bool:
    left_norm = _normalised(left)
    right_norm = _normalised(right)
    if not left_norm or not right_norm:
        return False
    if left_norm in right_norm or right_norm in left_norm:
        return True
    # Industry and a keyword that share a two-character taxonomy token are
    # treated as the same description, not an additional dimension.
    return _longest_common_substring(left_norm, right_norm) >= 2


def _metric_family(metric: str) -> str:
    text = _normalised(metric)
    for family, tokens in METRIC_FAMILY_TOKENS:
        if any(token.casefold() in text for token in tokens):
            return family
    return "other"


def _periods_compatible(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    left_key = _text(left.get("period_key"))
    right_key = _text(right.get("period_key"))
    if left_key == right_key == "snapshot":
        return True
    if not left_key or not right_key or "snapshot" in {left_key, right_key}:
        return False
    return left_key == right_key


def _deep_pair_grounded(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    context: Mapping[str, Any],
) -> bool:
    # A term explaining one side cannot also justify the unrelated side.
    return all(
        side["topic"] in context["topics"] or _term_matches(context["terms"], side["metric"])
        for side in (left, right)
    )


def _interest_boost(candidate: Mapping[str, Any], context: Mapping[str, Any]) -> float:
    topics: Mapping[str, int] = context["topics"]
    families: Mapping[str, int] = context["families"]
    boost = sum(max(0.8, 2.2 - 0.15 * topics[t]) for t in sorted(_candidate_topics(candidate)) if t in topics)
    for family in candidate.get("families") or set():
        if family in families:
            position = families[family]
            boost += max(0.2, 0.65 - 0.05 * position)
    if not topics and not families and not context.get("terms"):
        return 0.0
    return boost


def _candidate_score(candidate: Mapping[str, Any], context: Mapping[str, Any]) -> float:
    h_value = candidate["h"]
    k_value = candidate["k"]
    if candidate.get("mode") == "support":
        score = min(h_value, 20) * 0.18
        score += (k_value / candidate["n"]) * 0.25
        if candidate["kind"] in {"deep", "deep_pair"}:
            score += 0.40
        if candidate["kind"] == "deep_pair":
            score += 0.90
        if candidate["kind"] == "profile":
            score += 0.10
        score += _interest_boost(candidate, context)
        return score - 0.35
    rest_h = candidate["rest_h"]
    rest_k = candidate["rest_k"]
    cohort_rate = _rate(h_value, k_value) or 0.0
    rest_rate = _rate(rest_h, rest_k) or 0.0
    difference = cohort_rate - rest_rate
    lift = cohort_rate / rest_rate if rest_rate > 0 else 4.0
    score = difference * 4.0 + min(lift, 4.0) * 0.30
    score += min(h_value, 6) * 0.20
    score += (k_value / candidate["n"]) * 0.40
    if candidate["kind"] == "deep":
        score += 0.55
    if candidate["kind"] == "deep_pair":
        score += 0.90
    if len(candidate.get("features") or ()) == 2 and h_value >= 5:
        score += 0.1
    families = candidate.get("families") or set()
    if families == {"geography"} and "geography" not in context["families"]:
        score -= 0.45
    if families == {"size"} and "size" not in context["families"]:
        score -= 0.45
    if candidate["kind"] == "profile":
        score += 0.10
    score += _interest_boost(candidate, context)
    return score


# Technical metadata can answer an explicit audit question. The mere fact
# that a website has HTTPS, a domain filing, etc. is not a commercial finding.
_DETAIL_ONLY = {
    "https": ("https", "证书", "加密"),
    "app 下载": ("app下载", "应用下载", "移动应用"),
    "备案": ("备案", "域名治理"),
    "英文版": ("英文", "多语", "海外", "跨境", "翻译"),
    "未标记为官网": ("域名归属", "归属核实"),
    "竞品数量": ("竞品", "竞争对手"),
    "认缴投资金额": ("认缴", "出资金额"),
}


def _decision_metric(metric, terms):
    text = metric.casefold()
    return all(any(token in term for term in terms for token in anchors)
               for marker, anchors in _DETAIL_ONLY.items() if marker in text)


_OPERATING_QUESTIONS = {
    "investment": "被投企业是否独立收付款？哪些账户由本企业统一结算？",
    "organization": "合同是总部还是分支签的，款项最终进入哪个主体的账户？",
    "promotion": "历史推广由谁出资，线索由谁承接？签约主体是否与投放主体相同？",
    "website": "网站由谁运营，收到的询盘最后交给哪个团队、门店或经销商？",
    "factory": "哪些工序由企业自有产线完成，哪些委外？拟讨论的设备或服务对应哪个环节？",
    "technology": "这项技术已经用在哪项产品或工艺上？技术使用方和采购方是否相同？",
    "workforce": "涉及哪些用工主体？人员服务是各自签约还是集中办理？",
}


def _candidate_title(candidate: Mapping[str, Any]) -> str:
    if candidate["kind"] == "deep_pair":
        return (
            f"“{candidate['metric_a']}”>0 × “{candidate['metric_b']}”>0"
        )
    parts = [
        f"{FAMILY_LABELS.get(family, family)}“{value}”"
        for family, value in candidate["features"]
    ]
    cohort = " × ".join(parts)
    if candidate["kind"] == "deep":
        return f"{cohort} × “{candidate['metric']}”>0"
    return f"{cohort} 共现"


def _feature_phrase(features: Sequence[tuple[str, str]]) -> str:
    parts = [
        f"{FAMILY_LABELS.get(family, family)}“{value}”"
        for family, value in features
    ]
    if len(parts) == 1:
        return parts[0]
    return "且".join(parts)


def _cohort_phrase(candidate: Mapping[str, Any]) -> str:
    if candidate["kind"] == "profile":
        return _feature_phrase(candidate["population_features"])
    return _feature_phrase(candidate["features"])


def _metric_direction(candidate: Mapping[str, Any]) -> str:
    return f"“{candidate['metric']}”>0"


def _period_limitation(candidate: Mapping[str, Any]) -> str:
    if candidate["kind"] == "profile":
        return "特征来自来源快照；标签/资质存在不等于当前有效或采购需求。"
    if candidate["kind"] == "deep_pair":
        left = _period_phrase(candidate["period_a"], candidate["metric_a"])
        right = _period_phrase(candidate["period_b"], candidate["metric_b"])
        if (
            candidate["condition_period_key"] == "snapshot"
            and candidate["asserted_period_key"] == "snapshot"
        ):
            return "两项均为资料快照口径，只能分别读作快照事实，不能合并成同一业务期间的事件序列。"
        return (
            f"两项分别来自{left}与{right}；只描述各自期间内已取得的事实，"
            "不把不同期间拼成同一事件。"
        )
    period_phrase = _period_phrase(candidate["period"], candidate["metric"])
    if "累计" in candidate["metric"]:
        return f"指标为{period_phrase}，不等于本报告期间新增或事件计数。"
    if "快照" in candidate["period"] or "取得日" in candidate["period"]:
        return f"指标为{period_phrase}，不能当作同一业务期间的事件计数。"
    if "混合口径" in candidate["period"]:
        return f"指标为{period_phrase}，不同主体可能来自不同期间，不能相加成同口径总量。"
    return f"指标为{period_phrase}，不保证各主体同日或覆盖完整。"


def _format_candidate(candidate: Mapping[str, Any]) -> dict[str, Any]:
    h_value = candidate["h"]
    k_value = candidate["k"]
    cohort_n = candidate["n"]
    total_n = candidate.get("total_n", cohort_n)
    kind = candidate["kind"]
    mode = candidate.get("mode", "comparative")
    zero_count = int(candidate.get("zero_count") or max(0, k_value - h_value))
    cohort_phrase = _cohort_phrase(candidate) if kind in {"deep", "profile"} else ""
    asserted_phrase = (
        _feature_phrase((candidate["asserted_feature"],))
        if kind == "profile"
        else ""
    )
    cohort_rate = _rate(h_value, k_value) or 0.0
    rest_rate = _rate(candidate["rest_h"], candidate["rest_k"]) or 0.0
    if kind == "deep":
        metric_phrase = _metric_direction(candidate)
        if mode == "support":
            if zero_count > 0:
                finding = (
                    f"在{cohort_phrase}的 {cohort_n} 家客户中，该指标可判断 {k_value} 家，"
                    f"{h_value} 家有{metric_phrase}记录（{_pct(cohort_rate)}）；"
                    f"其中明确为 0 的 {zero_count} 家。"
                )
            else:
                finding = (
                    f"在{cohort_phrase}的 {cohort_n} 家客户中，{h_value} 家有明确"
                    f"{metric_phrase}记录；来源未同时给出该指标的明确零记录，"
                    f"不能计算占比（K={k_value}）。"
                )
        else:
            finding = (
                f"在{cohort_phrase}的 {cohort_n} 家客户中，{h_value}/{k_value} 家可判断者有"
                f"{metric_phrase}（{_pct(cohort_rate)}）；"
                f"名单其余 {candidate['rest_k']} 家可判断者中为 "
                f"{candidate['rest_h']}/{candidate['rest_k']} 家（{_pct(rest_rate)}）。"
            )
    elif kind == "deep_pair":
        condition_phrase = f"“{candidate['condition_metric']}”>0"
        asserted_metric_phrase = f"“{candidate['asserted_metric']}”>0"
        if mode == "support":
            if zero_count > 0:
                finding = (
                    f"在有{condition_phrase}记录的 {cohort_n} 家中，{h_value}/{k_value} 家"
                    f"可判断者同时有{asserted_metric_phrase}（{_pct(cohort_rate)}）；"
                    f"其中明确为 0 的 {zero_count} 家。"
                )
            else:
                finding = (
                    f"在有{condition_phrase}记录的 {cohort_n} 家中，{h_value} 家同时有"
                    f"{asserted_metric_phrase}的明确记录；来源未同时给出第二项指标的"
                    f"明确零记录，不能计算占比（K={k_value}）。"
                )
        else:
            finding = (
                f"在有{condition_phrase}记录的 {cohort_n} 家中，{h_value}/{k_value} 家"
                f"可判断者同时有{asserted_metric_phrase}（{_pct(cohort_rate)}）；"
                f"在第一项指标明确为 0 的 {candidate['rest_k']} 家中，"
                f"{candidate['rest_h']} 家有{asserted_metric_phrase}（{_pct(rest_rate)}）。"
            )
    else:
        finding = (
            f"在{cohort_phrase}的 {cohort_n} 家客户中，{h_value}/{k_value} 家可判断者同时带有"
            f"{asserted_phrase}（{_pct(cohort_rate)}）；"
            f"名单其余 {candidate['rest_k']} 家可判断者中为 "
            f"{candidate['rest_h']}/{candidate['rest_k']} 家（{_pct(rest_rate)}）。"
        )
    unknown = max(0, cohort_n - k_value)
    if unknown:
        finding += f"另有 {unknown} 家缺少可判断证据，未计入 K，也不当作“无”。"
    if mode == "support":
        if candidate["rest_k"]:
            finding += (
                f"名单其余可判断记录为 {candidate['rest_h']}/{candidate['rest_k']}；"
                "来源覆盖不足以支持提升或区分性结论。"
            )
        else:
            finding += "名单其余没有可比的可判断记录，不能作区分性比较。"
    if kind == "profile":
        finding += "该共现是名单内已取得标签/登记快照的描述，不是行业分布或市场结论。"
    elif kind == "deep":
        finding += f"该指标为{_period_phrase(candidate['period'], candidate['metric'])}。"
    else:
        finding += "两项指标须分别按各自来源期间和单位解读。"

    evidence_pairs_src: dict[str, list[str]] = {}
    for subject_id in sorted(candidate["positive_set"]):
        ids: list[str] = list(candidate.get("metric_evidence", {}).get(subject_id) or [])
        ids.extend(candidate.get("feature_evidence", {}).get(subject_id) or [])
        if ids:
            evidence_pairs_src[subject_id] = sorted(set(ids))
    all_ids = sorted({evidence_id for ids in evidence_pairs_src.values() for evidence_id in ids})
    evidence_truncated = len(all_ids) > MAX_EVIDENCE_IDS
    evidence_ids = all_ids[:MAX_EVIDENCE_IDS]
    pairs: list[dict[str, Any]] = []
    pairs_truncated = len(evidence_pairs_src) > MAX_EVIDENCE_PAIRS
    for subject_id in sorted(evidence_pairs_src)[:MAX_EVIDENCE_PAIRS]:
        ids = evidence_pairs_src[subject_id]
        if len(ids) > MAX_PAIR_EVIDENCE_IDS:
            pairs_truncated = True
        pairs.append({"subject_id": subject_id, "evidence_ids": ids[:MAX_PAIR_EVIDENCE_IDS]})

    source_fields = sorted(candidate.get("source_fields") or set())
    feature_fields = [
        f"{FAMILY_LABELS.get(family, family)}={value}"
        for family, value in candidate.get("features") or ()
    ]
    limit = (
        f"计数口径：H={h_value}，K={k_value}，N={total_n}（全名单）；"
        f"当前特征群 {cohort_n} 家，其中 K 为本群可判断数、H 为本群明确命中数；"
        f"K 仅含明确正面或明确为 0 的来源明细，缺失/未查询/错误不计为“无”。"
    )
    if mode == "support":
        limit += (
            "模式=观察到的重复组合（无足够未命中覆盖，不作区分性对照）；"
            f"来源在名单其余仅有 {candidate['rest_k']} 条可判断记录、"
            f"{candidate['rest_h']} 条为正。"
        )
    else:
        limit += (
            f"模式=有明确未命中/零覆盖的条件对照；"
            f"基线为其余 {candidate['rest_k']} 家可判断者、{candidate['rest_h']} 家命中。"
        )
    if kind == "deep":
        limit += (
            f"指标单位={candidate['unit'] or '标记/布尔字段'}；"
            f"来源字段={('、'.join(source_fields) or '未提供')}；"
            f"{_metric_caveat(candidate['metric'])}。"
        )
    elif kind == "deep_pair":
        limit += (
            f"条件指标单位={candidate['condition_unit'] or '标记/布尔字段'}；"
            f"第二项指标单位={candidate['asserted_unit'] or '标记/布尔字段'}；"
            f"来源字段={('、'.join(source_fields) or '未提供')}；"
            f"K 仅指“{candidate['condition_metric']}”为正且“{candidate['asserted_metric']}”"
            "可判断的主体数，不是全名单可判断数；"
            f"{_metric_caveat(candidate['condition_metric'])}；"
            f"{_metric_caveat(candidate['asserted_metric'])}。"
        )
    else:
        limit += (
            f"特征来源字段={('、'.join(source_fields) or '未提供')}；"
            "仅使用可单独解析的来源标签或明确资质字段；"
            "K 为当前特征群内两项均可判断的主体数，不是全名单可判断数。"
        )
    limit += _period_limitation(candidate)
    if kind == "deep" and feature_fields:
        limit += " 成员特征：" + "；".join(feature_fields) + "。"
    if evidence_truncated or pairs_truncated:
        limit += (
            " 证据号已截断；全部命中主体见 subject_ids，代表主体-证据对见 evidence_pairs。"
        )
    if mode == "support":
        limit += (
            " 这是名单内已取得证据的重复观察，不是与其余名单比较的提升、预测、"
            "因果结论或市场覆盖率。"
        )
    else:
        limit += " 这是名单内已取得证据的描述性对照，不是预测、因果结论或市场覆盖率。"

    if kind == "deep":
        question = (
            f"是否先把{cohort_phrase}中这 {h_value} 家有{_metric_direction(candidate)}记录的企业"
            f"列入下一轮访谈/名单复核，核实该记录与本次业务的匹配点，再决定是否扩大同类切片？"
        )
    elif kind == "deep_pair":
        question = (
            f"是否先核对这 {h_value} 家同时有“{candidate['condition_metric']}”和"
            f"“{candidate['asserted_metric']}”已取得记录的企业，确认两项事实是否指向"
            "同一业务场景，再决定是否作为下一轮访谈切片？"
        )
    else:
        question = (
            f"是否先抽查这 {h_value} 家{cohort_phrase}中同时具备{asserted_phrase}的企业，"
            "确认该特征是否属于同一业务线，再决定是否作为下一轮访谈切片？"
        )
    # Ask for a verifiable transaction/operating fact, not whether to make
    # another report. The questions follow observed dimensions, not an industry preset.
    for topic in (candidate.get("condition_topic"), candidate.get("asserted_topic"), candidate.get("topic")):
        if topic in _OPERATING_QUESTIONS:
            question = _OPERATING_QUESTIONS[topic]
            break
    return {
        "title": _candidate_title(candidate),
        "H": h_value,
        "K": k_value,
        "N": total_n,
        "subject_ids": sorted(candidate["positive_set"]),
        "evidence_ids": evidence_ids,
        "evidence_ids_truncated": evidence_truncated,
        "evidence_pairs": pairs,
        "evidence_pairs_truncated": pairs_truncated,
        "finding": finding,
        "question": question,
        "limit": limit,
    }


def _select_candidates(
    candidates: Sequence[Mapping[str, Any]],
    context: Mapping[str, Any],
) -> list[dict[str, Any]]:
    if not candidates:
        return []
    ordered = sorted(
        (c for c in candidates if c["total_n"] < 50 or c["h"] >= 5),
        key=lambda item: (
            -_candidate_score(item, context),
            _candidate_title(item),
            tuple(sorted(item["positive_set"])),
            tuple(sorted(item["subject_set"])),
            item["facet_key"],
        ),
    )
    selected: list[Mapping[str, Any]] = []
    remaining = list(ordered)
    while remaining and len(selected) < MAX_PATTERNS:
        best_index = 0
        best_adjusted: float | None = None
        for index, candidate in enumerate(remaining):
            if any(
                candidate["facet_key"] == prior["facet_key"]
                or _jaccard(set(candidate["positive_set"]), set(prior["positive_set"]))
                >= MAX_SUBJECT_OVERLAP
                for prior in selected
            ):
                continue
            adjustment = 0.0
            for prior in selected:
                if _candidate_topics(candidate) & _candidate_topics(prior):
                    adjustment += 0.45
                adjustment += 0.08 * len(
                    set(candidate.get("families") or ()) & set(prior.get("families") or ())
                )
            adjusted = _candidate_score(candidate, context) - adjustment
            if best_adjusted is None or adjusted > best_adjusted:
                best_adjusted = adjusted
                best_index = index
        if best_adjusted is None:
            break
        selected.append(remaining.pop(best_index))
    return [_format_candidate(candidate) for candidate in selected]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def discover_patterns(
    profiles: Sequence[Mapping[str, Any]] | None,
    topic_rows: Sequence[Mapping[str, Any]] | None,
    interests: Sequence[Any] | None,
    evidence: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return up to three evidence-backed additional dimension patterns.

    ``profiles`` are report-normalised profile rows; ``topic_rows`` are the
    frozen core topic rows (summary and subject kinds are accepted, but only
    subject rows can support a positive fact); ``interests`` is the routing
    priority list of ``topic:<topic>``, ``term:<literal>`` and profile family
    keys; ``evidence`` is the unchanged wire evidence list used to ground
    exact source fields.

    The function deliberately returns ``[]`` when no profile, no recognised
    interest, or no business-grounded evidence exists.  A missing deep topic
    never falls back to a canned industry × size × money recipe.
    """

    rows = _normalise_profiles(profiles)
    if not rows:
        return []
    context = _normalise_interests(interests)
    if not context["topics"] and not context["families"] and not context.get("terms"):
        return []
    index = _EvidenceIndex(evidence)
    as_of = _global_as_of(rows, index)
    atoms = _build_atoms(rows, index, as_of)
    all_subjects = {row["subject_id"] for row in rows}
    facets = _build_facets(all_subjects, topic_rows, index)
    facets = {k: v for k, v in facets.items() if _decision_metric(v["metric"], context["terms"])}
    if not atoms and not facets:
        return []
    candidates: list[dict[str, Any]] = []
    if facets:
        candidates.extend(_deep_pair_candidates(facets, all_subjects, context))
        candidates.extend(_deep_candidates_from_facets(facets, atoms, all_subjects, context))
    # Profile-only patterns are useful when the report is base-only, but they
    # are gated by a literal business term and ranked below deep facts.
    candidates.extend(_base_candidates(atoms, all_subjects, context))
    return _select_candidates(candidates, context)
