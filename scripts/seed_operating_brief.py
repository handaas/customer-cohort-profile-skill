#!/usr/bin/env python3
"""Offline operating brief for a user-confirmed all-positive seed cohort.

The script reads one immutable combined ``report.json`` (the snapshot that
already contains the prior and newly collected route evidence).  It never
calls the MCP server, the network, a model, or an external service.

Outputs (written under ``--output-dir``):

* ``operating_brief.html`` -- compact static A4 brief, ready for browser print.
* ``operating_brief.xlsx`` -- filterable seed facts, coverage, exact-ID lists,
  and a formula-driven next-list screening sheet.
* ``operating_brief_audit.json`` -- optional structured audit with per-rule
  subject IDs and the digest split (``--audit-json`` overrides its path).

The cohort must be explicitly declared all-positive by the operator.  The
script refuses to run without ``--positive-seeds``.  It does not score
companies, predict deposit balances, or treat judicial records as a value
criterion.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from common import OUTPUT

try:
    import xlsxwriter
except ImportError:  # pragma: no cover - declared dependency
    xlsxwriter = None


DEFAULT_SALT = "portrait-multi-20261124"
SPLIT_LABEL = "按 SHA256('<salt>|<subject_id>') 升序，前半发现、后半复核；改变盐值属于另一次探索，不是独立验证。"
SCOPE_NOTE = "按企业主体去重，未按集团归并；不推断法人独立性"
PRIOR_WINDOW = (date(2024, 1, 1), date(2025, 12, 31))

# Fixed catalog identifiers; no company identifiers are hardcoded.
FACE = "66dbccbec7a7e3460f5e613f"
TAG = "669e531ce1fd7bff82321d8d"
BRANCH = "669fa757c629692bdb8d80b7"
HIRING = "66b338e274bf098447db7f09"
PATENT = "66d5b7df537c3f61d646c230"
INVEST = "669e5ee54efb02e6f96c7c9c"
PROMOTION = "66c33eff3c0917a9a02febdd"
DOMAIN = "66a0f258ce3408eb23b56706"
SITE = "66bf124bf134a4c21b4fc2cb"
LEGAL = "66bb1aa834d3cd3e43928163"
ANOMALY = "66a248f381d41651f2689d95"
PROJECTS = "66bf124bf134a4c21b4fc2fa"
SOCIAL = "66a25a5fc9953b6f556f310c"

PRODUCTS: tuple[tuple[str, str, str], ...] = (
    (FACE, "工商照面", "base"),
    (TAG, "企业标签", "base"),
    (BRANCH, "分支机构", "organization"),
    (HIRING, "招聘明细", "performance"),
    (PATENT, "专利统计", "technology"),
    (INVEST, "对外投资", "investment"),
    (PROMOTION, "推广情况", "promotion"),
    (DOMAIN, "域名信息", "website"),
    (SITE, "企业官网信息", "website"),
    (LEGAL, "法律诉讼风险概况", "risk"),
    (ANOMALY, "经营异常", "risk"),
    (PROJECTS, "企业招投标信息", "projects"),
    (SOCIAL, "社保信息", "workforce"),
)
PRODUCT_NAME = {pid: name for pid, name, _ in PRODUCTS}
PRODUCT_TOPIC = {pid: topic for pid, _, topic in PRODUCTS}

# Field-specific client metrics.  Product-level H only means "observed
# record"; these labels keep homepage flags, legal totals and anomaly counts
# separate from that generic signal.
M_INVEST_TOTAL = "对外投资总数（累计快照）"
M_INVEST_COMPANIES = "已披露被投资企业数"
M_PROMO_LAST = "最后推广时间"
M_PROMO_SOURCES = "推广渠道"
M_PROMO_LINKS = "推广链接数量"
M_DOMAIN_OFFICIAL_COUNT = "标记为官网的域名数"
M_DOMAIN_RELATED_COUNT = "未标记为官网的域名数"
M_DOMAIN_FILING_COUNT = "已备案域名数"
M_ANOMALY_TOTAL = "经营异常数量（接口累计）"
M_SITE_FUNCTIONS = {
    "domainApplyTrial": "官网产品/试用模块",
    "domainSolution": "官网解决方案模块",
    "domainCustomerCase": "官网客户案例模块",
    "domainMerchant": "官网招商加盟模块",
}
M_LEGAL_TOTALS = (
    ("caTotal", "法院公告总数（累计快照）", "法院公告"),
    ("caLianTotal", "立案公告总数（累计快照）", "立案公告"),
    ("caKaitingTotal", "开庭公告总数（累计快照）", "开庭公告"),
    ("jdTotal", "裁判文书总数（累计快照）", "裁判文书"),
    ("enforcementTotal", "被执行人总数（累计快照）", "被执行人"),
    ("edTotal", "失信被执行人总数（累计快照）", "失信被执行人"),
    ("limitedTotal", "限制高消费总数（累计快照）", "限制高消费"),
)
M_LEGAL_RECORDS = {
    "caList": "法院公告记录数",
    "caLianList": "立案公告记录数",
    "caKaitingList": "开庭公告记录数",
    "jdList": "裁判文书记录数",
    "enforcementList": "被执行人记录数",
    "edList": "失信被执行人记录数",
    "limitedList": "限制高消费记录数",
}
NULL_TOKENS = {
    "",
    "-",
    "--",
    "—",
    "–",
    "/",
    "null",
    "none",
    "n/a",
    "na",
    "未披露",
    "未公开",
    "暂无",
    "无",
    "无数据",
    "未知",
}
POSITIVE_LABELS = {"是", "有", "true", "yes", "y", "1", "官网", "官方网站", "官方", "已备案"}
NEGATIVE_LABELS = {"否", "无", "false", "no", "n", "0", "非官网", "不是", "未标记"}
OPERATING_POSITIVE = ("在营", "存续", "在业", "开业", "营业", "正常", "在册")
OPERATING_NEGATIVE = ("注销", "吊销", "撤销", "停业", "清算", "关闭", "歇业", "迁出", "非正常")
STANDARD_SIZES = ("大型企业", "中型企业", "小型企业", "微型企业")


# ---------------------------------------------------------------------------
# Basic parsing helpers.
# ---------------------------------------------------------------------------


def text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)
    if isinstance(value, str):
        return value.strip()
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


def number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return float(value)
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "").replace("，", "")
        cleaned = re.sub(r"\s*(万元|亿元|万美元|万件|美元|元|万|%|％|人|个|家|件|条|年|月|天)$", "", cleaned)
        if re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", cleaned):
            try:
                return float(cleaned)
            except ValueError:
                return None
    return None


def integer(value: Any) -> Optional[int]:
    parsed = number(value)
    if parsed is None:
        return None
    if parsed == int(parsed):
        return int(parsed)
    return int(parsed)


def parse_list(value: Any) -> Optional[list[str]]:
    """Parse a source list.  ``None`` means the field was absent."""
    if value is None:
        return None
    if isinstance(value, list):
        out = [text(item) for item in value]
        return [item for item in out if item and item.casefold() not in NULL_TOKENS]
    if isinstance(value, dict):
        out = [text(item) for item in value.values()]
        return [item for item in out if item and item.casefold() not in NULL_TOKENS]
    raw = text(value)
    if raw.casefold() in NULL_TOKENS:
        return []
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            return parse_list(parsed)
    pieces = re.split(r"[,，;；、|\n]+", raw.strip("[]\"' "))
    return [piece.strip(" \"'") for piece in pieces if piece.strip(" \"'")]


def parse_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def norm_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 1:
            return True
        if value == 0:
            return False
        return None
    if isinstance(value, str):
        label = value.strip().casefold()
        if label in POSITIVE_LABELS:
            return True
        if label in NEGATIVE_LABELS:
            return False
    return None


def operating_status(value: Any) -> Optional[bool]:
    label = re.sub(r"\s+", "", text(value))
    if not label:
        return None
    if any(token in label for token in OPERATING_NEGATIVE):
        return False
    if any(token in label for token in OPERATING_POSITIVE):
        return True
    return None


def parse_date_value(value: Any) -> tuple[Optional[date], str]:
    if isinstance(value, datetime):
        return value.date(), "day"
    if isinstance(value, date):
        return value, "day"
    if isinstance(value, bool) or value is None:
        return None, ""
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not value.is_integer():
            return None, ""
        year = int(value)
        if 1900 <= year <= 2100:
            return date(year, 1, 1), "year"
        return None, ""
    raw = text(value)
    if not raw:
        return None, ""
    for pattern, gran in (
        (r"^((?:19|20)\d{2})-(\d{2})-(\d{2})(?:[T ].*)?$", "day"),
        (r"^((?:19|20)\d{2})/(\d{2})/(\d{2})$", "day"),
        (r"^((?:19|20)\d{2})\.(\d{2})\.(\d{2})$", "day"),
        (r"^((?:19|20)\d{2})(\d{2})(\d{2})$", "day"),
        (r"^((?:19|20)\d{2})年(\d{1,2})月(\d{1,2})日", "day"),
        (r"^((?:19|20)\d{2})-(\d{2})$", "month"),
        (r"^((?:19|20)\d{2})(\d{2})$", "month"),
        (r"^((?:19|20)\d{2})年(\d{1,2})月", "month"),
        (r"^((?:19|20)\d{2})(?:年|年度)?$", "year"),
    ):
        match = re.match(pattern, raw)
        if not match:
            continue
        try:
            if gran == "day":
                return date(int(match.group(1)), int(match.group(2)), int(match.group(3))), "day"
            if gran == "month":
                return date(int(match.group(1)), int(match.group(2)), 1), "month"
            return date(int(match.group(1)), 1, 1), "year"
        except ValueError:
            continue
    return None, ""


def minus_years(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year - years)
    except ValueError:
        return value.replace(year=value.year - years, day=28)


def in_window(observed: date, gran: str, start: date, end: date) -> bool:
    if gran == "day":
        return start <= observed <= end
    if gran == "month":
        return (start.year, start.month) <= (observed.year, observed.month) <= (end.year, end.month)
    return start.year <= observed.year <= end.year


def age_ten_years(found: Optional[date], gran: str, as_of: date) -> Optional[bool]:
    """Conservative 10-year test.

    Day precision is exact.  Month/year precision only answers when the
    anniversary cannot fall on both sides of the cutoff.
    """
    if found is None:
        return None
    if gran == "day":
        return minus_years(as_of, 10) >= found
    if gran == "month":
        years = as_of.year - found.year
        if years > 10:
            return True
        if years < 10:
            return False
        if as_of.month > found.month:
            return True
        if as_of.month < found.month:
            return False
        return None
    years = as_of.year - found.year
    if years > 10:
        return True
    if years < 10:
        return False
    return None


def field_tail(field: str) -> str:
    return str(field or "").rsplit(".", 1)[-1]


def evidence_ids(events: Iterable[Mapping[str, Any]]) -> tuple[str, ...]:
    out: list[str] = []
    for item in events:
        value = item.get("evidence_id")
        if isinstance(value, str) and value and value not in out:
            out.append(value)
    return tuple(out)


def json_digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return "sha256:" + hasher.hexdigest()


def load_report(path: Path) -> dict[str, Any]:
    try:
        with path.open(encoding="utf-8-sig") as stream:
            data = json.load(stream)
    except (OSError, UnicodeError, ValueError) as exc:
        raise SystemExit(f"不能读取报告 JSON：{exc}") from None
    if not isinstance(data, dict):
        raise SystemExit("报告 JSON 顶层必须是对象。")
    if isinstance(data.get("core_analysis"), dict):
        return data
    for key in ("report", "data"):
        nested = data.get(key)
        if isinstance(nested, dict) and isinstance(nested.get("core_analysis"), dict):
            return nested
    # A flat combined evidence object is accepted for offline reconciliation.
    if any(isinstance(data.get(key), list) for key in ("evidence", "coverage", "profiles")):
        data.setdefault("core_analysis", {})
        for key in ("evidence", "coverage", "profiles", "mappings", "topics", "distributions"):
            if isinstance(data.get(key), list):
                data["core_analysis"][key] = data[key]
        return data
    raise SystemExit("报告 JSON 缺少 core_analysis；请传入不可变的合并报告。")


def as_of_date(report: Mapping[str, Any]) -> date:
    for source in (report.get("subject", {}), report.get("caliber", {})):
        if isinstance(source, Mapping):
            parsed, gran = parse_date_value(source.get("as_of"))
            if parsed and gran == "day":
                return parsed
    latest = None
    core = report.get("core_analysis") or {}
    for item in core.get("evidence", []):
        parsed, gran = parse_date_value(item.get("acquired_at"))
        if parsed and gran == "day" and (latest is None or parsed > latest):
            latest = parsed
    if latest:
        return latest
    raise SystemExit("报告缺少资料时点（subject.as_of/caliber.as_of）。")


# ---------------------------------------------------------------------------
# Fact and rule records.
# ---------------------------------------------------------------------------


FACT_LABELS = {
    "yes": "是",
    "no_zero": "否（明确0）",
    "no_records": "否（无记录）",
    "no_observed": "否（明确未见）",
    "unknown_not_queried": "待补证（未查询）",
    "unknown_error": "待补证（查询错误）",
    "unknown_partial": "待补证（部分页）",
    "unknown_missing": "待补证（字段未返回）",
    "unknown": "待补证",
    "not_applicable": "不适用",
}


@dataclass
class Fact:
    value: Optional[bool]
    state: str
    detail: str = ""
    evidence_ids: tuple[str, ...] = ()
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return FACT_LABELS.get(self.state, "待补证")

    @property
    def rule_label(self) -> str:
        if self.value is True:
            return "是"
        if self.value is False:
            return "否"
        return "待补证"


@dataclass
class Rule:
    key: str
    code: str
    name: str
    family: str
    conditions: list[tuple[str, Fact]]
    prompt: str
    boundary: str
    definition: str
    state_override: Optional[str] = None
    override_note: str = ""

    @property
    def state(self) -> str:
        if self.state_override:
            return self.state_override
        if any(fact.value is False for _, fact in self.conditions):
            return "未命中"
        if all(fact.value is True for _, fact in self.conditions):
            return "命中"
        return "待补证"

    @property
    def hit(self) -> bool:
        return self.state == "命中"

    @property
    def both_known(self) -> bool:
        return all(fact.value is not None for _, fact in self.conditions)

    @property
    def condition_summary(self) -> str:
        return " 且 ".join(f"{label}={fact.rule_label}" for label, fact in self.conditions)


@dataclass
class RuleStats:
    rule: Rule
    hit: list[str] = field(default_factory=list)
    both_known: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    miss: list[str] = field(default_factory=list)
    discovery_hits: list[str] = field(default_factory=list)
    validation_hits: list[str] = field(default_factory=list)
    sectors: list[str] = field(default_factory=list)
    overlap_prior: list[str] = field(default_factory=list)
    beyond_prior: list[str] = field(default_factory=list)
    beyond_prior_confirmed: list[str] = field(default_factory=list)

    @property
    def threshold_met(self) -> bool:
        return (
            len(self.discovery_hits) >= 5
            and len(self.validation_hits) >= 5
            and len(self.sectors) >= 2
        )

    @property
    def threshold_label(self) -> str:
        return "达到" if self.threshold_met else "未达"


# ---------------------------------------------------------------------------
# Evidence and topic indexes.
# ---------------------------------------------------------------------------


class EvidenceIndex:
    def __init__(self, core: Mapping[str, Any]):
        self.events = [e for e in core.get("evidence", []) if isinstance(e, Mapping)]
        self.by_sp: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
        self.by_subject: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for item in self.events:
            sid = text(item.get("subject_id") or item.get("entity_id"))
            pid = text(item.get("product_id"))
            if not sid or not pid:
                continue
            self.by_sp[(sid, pid)].append(item)
            self.by_subject[sid].append(item)
        self.coverage: dict[tuple[str, str], Mapping[str, Any]] = {}
        for item in core.get("coverage", []):
            if not isinstance(item, Mapping):
                continue
            sid = text(item.get("subject_id") or item.get("entity_id"))
            pid = text(item.get("product_id"))
            if sid and pid:
                self.coverage[(sid, pid)] = item
        self.summary_topics: dict[tuple[str, str], Mapping[str, Any]] = {}
        self.subject_topics: dict[tuple[str, str, str], Mapping[str, Any]] = {}
        for item in core.get("topics", []):
            if not isinstance(item, Mapping):
                continue
            pid = text(item.get("product_id"))
            metric = text(item.get("metric"))
            if not pid or not metric:
                continue
            if item.get("row_kind") == "summary":
                self.summary_topics[(pid, metric)] = item
            elif item.get("row_kind") == "subject":
                sid = text(item.get("subject_id"))
                if sid:
                    self.subject_topics[(sid, pid, metric)] = item

    def events_for(self, sid: str, pid: str) -> list[Mapping[str, Any]]:
        return self.by_sp.get((sid, pid), [])

    def roots(self, sid: str, pid: str, names: Optional[set[str]] = None) -> list[Mapping[str, Any]]:
        out = []
        for item in self.events_for(sid, pid):
            field = text(item.get("source_field"))
            if "." in field:
                continue
            if names is None or field in names:
                out.append(item)
        return out

    def field_events(self, sid: str, pid: str, names: set[str]) -> list[Mapping[str, Any]]:
        return [
            item
            for item in self.events_for(sid, pid)
            if field_tail(text(item.get("source_field"))) in names
        ]

    def coverage_for(self, sid: str, pid: str) -> Optional[Mapping[str, Any]]:
        return self.coverage.get((sid, pid))

    def topic_summary(self, pid: str, metric: str) -> Optional[Mapping[str, Any]]:
        return self.summary_topics.get((pid, metric))

    def topic_subject(self, sid: str, pid: str, metric: str) -> Optional[Mapping[str, Any]]:
        return self.subject_topics.get((sid, pid, metric))

    def evidence_count(self, sid: str, pid: str) -> int:
        return len(self.by_sp.get((sid, pid), []))


def coverage_flags(cov: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    if not cov:
        return {
            "state": None,
            "label": "无覆盖记录",
            "partial": False,
            "conclusive": False,
            "record_count": 0,
            "reason": "",
        }
    state = text(cov.get("state"))
    reason = text(cov.get("reason"))
    partial = "page_limited" in reason or "partial_fetch" in reason
    conclusive = state == "empty" and bool(cov.get("denominator_eligible"))
    labels = {
        "covered": "有记录",
        "empty": "空返回（无记录）",
        "not_queried": "未查询",
        "not_applicable": "不适用",
        "error": "查询错误",
    }
    label = labels.get(state, state or "无覆盖记录")
    if partial:
        label += "（部分页）"
    return {
        "state": state,
        "label": label,
        "partial": partial,
        "conclusive": conclusive,
        "record_count": integer(cov.get("record_count")) or 0,
        "reason": reason,
    }


def fact_from_coverage(cov: Optional[Mapping[str, Any]], detail: str = "") -> Fact:
    flags = coverage_flags(cov)
    state = flags["state"]
    if state == "not_queried":
        return Fact(None, "unknown_not_queried", detail or flags["label"])
    if state == "error":
        return Fact(None, "unknown_error", detail or flags["label"])
    if state == "not_applicable":
        return Fact(None, "not_applicable", detail or flags["label"])
    if flags["partial"]:
        return Fact(None, "unknown_partial", detail or flags["label"])
    if state == "empty":
        return Fact(False, "no_records", detail or flags["label"])
    return Fact(None, "unknown_missing", detail or flags["label"])


def first_text(events: Iterable[Mapping[str, Any]]) -> str:
    for item in events:
        if item.get("status") in ("observed", "zero"):
            value = text(item.get("raw_value"))
            if not value:
                value = text(item.get("display_value"))
            if value and value.casefold() not in NULL_TOKENS:
                return value
    return ""


def first_list(events: Iterable[Mapping[str, Any]]) -> Optional[list[str]]:
    for item in events:
        if item.get("status") in ("observed", "zero"):
            value = parse_list(item.get("raw_value"))
            if value is None:
                value = parse_list(item.get("display_value"))
            if value is not None:
                return value
    return None


def first_number(events: Iterable[Mapping[str, Any]]) -> Optional[float]:
    for item in events:
        if item.get("status") in ("observed", "zero"):
            value = number(item.get("numeric_value"))
            if value is None:
                value = number(item.get("raw_value"))
            if value is None:
                value = number(item.get("display_value"))
            if value is not None:
                return value
    return None


def topic_value(index: EvidenceIndex, pid: str, metric: str) -> Optional[float]:
    row = index.topic_summary(pid, metric)
    if not row:
        return None
    return number(row.get("value"))


def group_records(events: Iterable[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in events:
        source_field = text(item.get("source_field"))
        if "." not in source_field:
            continue
        record_id = text(item.get("source_record_id")) or source_field
        groups[record_id].append(item)
    return dict(groups)


def group_by_prefix(events: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], list[Mapping[str, Any]]]:
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for item in events:
        source_field = text(item.get("source_field"))
        if "." not in source_field:
            continue
        prefix, _ = source_field.split(".", 1)
        record_id = text(item.get("source_record_id")) or source_field
        groups[(prefix, record_id)].append(item)
    return dict(groups)


def group_status(group: Iterable[Mapping[str, Any]], name: str = "operStatus") -> Optional[bool]:
    for item in group:
        if field_tail(text(item.get("source_field"))) != name:
            continue
        if item.get("status") not in ("observed", "zero"):
            continue
        value = text(item.get("raw_value")) or text(item.get("display_value"))
        parsed = operating_status(value)
        if parsed is not None:
            return parsed
        if value:
            return None
    return None


def fact_branch(index: EvidenceIndex, sid: str) -> Fact:
    events = index.events_for(sid, BRANCH)
    cov = index.coverage_for(sid, BRANCH)
    flags = coverage_flags(cov)
    groups = group_records(events)
    total = first_number(index.roots(sid, BRANCH, {"total"}))
    statuses = [(record_id, group_status(group)) for record_id, group in groups.items()]
    positives = [record_id for record_id, status in statuses if status is True]
    negatives = [record_id for record_id, status in statuses if status is False]
    unknown = [record_id for record_id, status in statuses if status is None]
    base_detail = f"分支记录 {len(groups)} 条"
    if total is not None:
        base_detail += f"；接口总数 {int(total)}"
    if positives:
        return Fact(
            True,
            "yes",
            f"在营/存续分支 {len(positives)} 条；{base_detail}",
            evidence_ids(events),
            {"active": len(positives), "records": len(groups), "total": total},
        )
    if groups:
        if len(negatives) == len(groups):
            if flags["partial"]:
                return Fact(None, "unknown_partial", f"仅见非在营状态，但{base_detail}且部分页", evidence_ids(events),
                            {"active": 0, "records": len(groups), "total": total})
            if total is not None and total > len(groups):
                return Fact(None, "unknown_missing", f"仅见非在营状态，但总数 {int(total)} 大于记录数", evidence_ids(events),
                            {"active": 0, "records": len(groups), "total": total})
            return Fact(False, "no_observed", f"已见分支均非在营；{base_detail}", evidence_ids(events),
                        {"active": 0, "records": len(groups), "total": total})
        if unknown:
            return Fact(None, "unknown_missing", f"部分分支状态未返回；{base_detail}", evidence_ids(events),
                        {"active": 0, "records": len(groups), "total": total})
    if flags["state"] == "empty" and flags["conclusive"]:
        if total is not None and total > 0:
            return Fact(None, "unknown_missing", f"接口总数 {int(total)} 为正，但未返回分支记录", evidence_ids(events),
                        {"active": 0, "records": 0, "total": total})
        detail = "空返回，未返回分支记录"
        if total is not None:
            detail += f"；接口总数 {int(total)}"
        return Fact(False, "no_records", detail, evidence_ids(events), {"active": 0, "records": 0, "total": total})
    if flags["state"] == "not_queried":
        return Fact(None, "unknown_not_queried", "分支机构未查询", evidence_ids(events),
                    {"active": 0, "records": len(groups), "total": total})
    if flags["state"] == "error":
        return Fact(None, "unknown_error", "分支机构查询错误", evidence_ids(events),
                    {"active": 0, "records": len(groups), "total": total})
    if flags["partial"]:
        return Fact(None, "unknown_partial", f"分支机构部分页；{base_detail}", evidence_ids(events),
                    {"active": 0, "records": len(groups), "total": total})
    return Fact(None, "unknown_missing", f"未取得可判断的分支状态；{base_detail}", evidence_ids(events),
                {"active": 0, "records": len(groups), "total": total})


def fact_age(profile: Mapping[str, Any], as_of: date) -> Fact:
    found, gran = parse_date_value(profile.get("found_time"))
    found_year = integer(profile.get("found_year"))
    age_hint = number(profile.get("age_years"))
    if found is not None:
        age_test = age_ten_years(found, gran, as_of)
        if gran == "day":
            years = as_of.year - found.year - ((as_of.month, as_of.day) < (found.month, found.day))
        else:
            years = as_of.year - found.year
        detail = f"成立日期 {found.isoformat()}；截至 {as_of.isoformat()} 按{gran}精度约 {max(years, 0)} 年"
        if age_test is True:
            return Fact(True, "yes", detail, (), {"years": years, "granularity": gran})
        if age_test is False:
            return Fact(False, "no_observed", detail, (), {"years": years, "granularity": gran})
        if age_hint is not None:
            if age_hint >= 10:
                return Fact(True, "yes", detail + "；画像成立年数≥10", (), {"years": age_hint, "granularity": gran})
            return Fact(False, "no_observed", detail + "；画像成立年数<10", (), {"years": age_hint, "granularity": gran})
        return Fact(None, "unknown_missing", detail + "；月/年精度不能确定十周年日", (), {"years": years, "granularity": gran})
    if found_year:
        years = as_of.year - found_year
        detail = f"仅有成立年份 {found_year}；截至 {as_of.isoformat()} 约 {years} 年"
        if years > 10:
            return Fact(True, "yes", detail, (), {"years": years, "granularity": "year"})
        if years < 10:
            return Fact(False, "no_observed", detail, (), {"years": years, "granularity": "year"})
        if age_hint is not None:
            if age_hint >= 10:
                return Fact(True, "yes", detail + "；画像成立年数≥10", (), {"years": age_hint, "granularity": "year"})
            return Fact(False, "no_observed", detail + "；画像成立年数<10", (), {"years": age_hint, "granularity": "year"})
        return Fact(None, "unknown_missing", detail + "；年份精度不能确定十周年日", (), {"years": years, "granularity": "year"})
    if age_hint is not None:
        if age_hint >= 10:
            return Fact(True, "yes", f"画像成立年数 {age_hint:g}（无完整成立日期）", (), {"years": age_hint, "granularity": "hint"})
        return Fact(False, "no_observed", f"画像成立年数 {age_hint:g}（无完整成立日期）", (), {"years": age_hint, "granularity": "hint"})
    return Fact(None, "unknown_missing", "成立日期/成立年份未返回", (), {"years": None, "granularity": ""})


PATENT_FIELDS = {
    "inventionAppPatentCount": "发明申请",
    "inventionLicPatentCount": "发明授权",
    "utilityModelPatentCount": "实用新型",
    "appearanceDesignPatentCount": "外观设计",
}


def fact_patent(index: EvidenceIndex, sid: str) -> Fact:
    events = index.events_for(sid, PATENT)
    cov = index.coverage_for(sid, PATENT)
    flags = coverage_flags(cov)
    stat_events = index.roots(sid, PATENT, {"patentTypeStat"})
    counts: dict[str, float] = {}
    for item in stat_events:
        if item.get("status") not in ("observed", "zero"):
            continue
        payload = parse_dict(item.get("raw_value"))
        for key, value in payload.items():
            parsed = number(value)
            if parsed is not None:
                counts[text(key)] = parsed
    if counts:
        positive = {key: value for key, value in counts.items() if value > 0}
        detail = "；".join(
            f"{PATENT_FIELDS.get(key, key)} {int(value) if value.is_integer() else value}"
            for key, value in counts.items()
        )
        invention = counts.get("inventionLicPatentCount")
        if positive:
            return Fact(True, "yes", detail, evidence_ids(stat_events),
                        {"counts": counts, "invention": invention})
        return Fact(False, "no_zero", detail, evidence_ids(stat_events),
                    {"counts": counts, "invention": invention})
    # Fallback only when the cumulative type distribution is absent: an
    # observed yearly series can still prove a positive patent count, but it
    # is labelled as a lower-bound fallback and is not presented as a total.
    series_values = []
    for item in events:
        if field_tail(text(item.get("source_field"))) not in PATENT_FIELDS:
            continue
        if "." not in text(item.get("source_field")):
            continue
        value = number(item.get("numeric_value")) or number(item.get("raw_value"))
        if value is not None:
            series_values.append(value)
    if any(value > 0 for value in series_values):
        return Fact(True, "yes", "累计类型分布未返回；按年度序列见正数（下界）", evidence_ids(events),
                    {"counts": {}, "invention": None})
    if flags["state"] == "empty" and flags["conclusive"]:
        return Fact(False, "no_records", "专利统计空返回，无记录", evidence_ids(events),
                    {"counts": {}, "invention": None})
    if flags["state"] == "not_queried":
        return Fact(None, "unknown_not_queried", "专利统计未查询", evidence_ids(events),
                    {"counts": {}, "invention": None})
    if flags["state"] == "error":
        return Fact(None, "unknown_error", "专利统计查询错误", evidence_ids(events),
                    {"counts": {}, "invention": None})
    if flags["partial"]:
        return Fact(None, "unknown_partial", "专利统计部分页", evidence_ids(events),
                    {"counts": {}, "invention": None})
    return Fact(None, "unknown_missing", "累计专利类型分布未返回", evidence_ids(events),
                {"counts": {}, "invention": None})


def fact_hiring(index: EvidenceIndex, sid: str) -> Fact:
    events = index.events_for(sid, HIRING)
    cov = index.coverage_for(sid, HIRING)
    flags = coverage_flags(cov)
    groups = group_records(events)
    in_window_dates: list[date] = []
    parsed_dates: list[date] = []
    jobs: set[tuple[str, str, str]] = set()
    cities: set[str] = set()
    for record_id, group in groups.items():
        date_text = ""
        date_value: Optional[date] = None
        date_gran = ""
        job = ""
        city = ""
        for item in group:
            tail = field_tail(text(item.get("source_field")))
            if tail == "recruitingPublishedTime" and item.get("status") in ("observed", "zero"):
                date_text = text(item.get("raw_value")) or text(item.get("display_value"))
                parsed, gran = parse_date_value(date_text)
                if parsed is not None and gran in ("day", "month", "year"):
                    date_value = parsed
                    date_gran = gran
                    if in_window(parsed, gran, *PRIOR_WINDOW):
                        in_window_dates.append(parsed)
                    parsed_dates.append(parsed)
            elif tail == "recruitingName":
                job = text(item.get("raw_value")) or text(item.get("display_value"))
            elif tail == "recruitingCity":
                city = text(item.get("raw_value")) or text(item.get("display_value"))
        if date_value is not None and in_window(date_value, date_gran, *PRIOR_WINDOW):
            jobs.add((job, city, date_text))
        if city:
            cities.add(city)
    detail = f"招聘记录 {len(groups)} 条；2024–25 窗口内有日期 {len(in_window_dates)} 条"
    if cities:
        detail += "；招聘地 " + "、".join(sorted(cities)[:4])
    if in_window_dates:
        return Fact(
            True,
            "yes",
            detail,
            evidence_ids(events),
            {"in_window": len(in_window_dates), "jobs": len(jobs), "latest": max(in_window_dates).isoformat(),
             "records": len(groups)},
        )
    if groups and parsed_dates and not flags["partial"]:
        return Fact(
            False,
            "no_observed",
            f"有招聘记录，但日期均不在 2024-01-01–2025-12-31；{detail}",
            evidence_ids(events),
            {"in_window": 0, "jobs": 0, "latest": max(parsed_dates).isoformat(), "records": len(groups)},
        )
    if flags["state"] == "empty" and flags["conclusive"]:
        return Fact(False, "no_records", "招聘明细空返回，无记录", evidence_ids(events),
                    {"in_window": 0, "jobs": 0, "latest": "", "records": 0})
    if flags["state"] == "not_queried":
        return Fact(None, "unknown_not_queried", "招聘明细未查询", evidence_ids(events),
                    {"in_window": 0, "jobs": 0, "latest": "", "records": len(groups)})
    if flags["state"] == "error":
        return Fact(None, "unknown_error", "招聘明细查询错误", evidence_ids(events),
                    {"in_window": 0, "jobs": 0, "latest": "", "records": len(groups)})
    if flags["partial"]:
        return Fact(None, "unknown_partial", f"招聘明细部分页；{detail}", evidence_ids(events),
                    {"in_window": 0, "jobs": 0, "latest": "", "records": len(groups)})
    if groups:
        return Fact(None, "unknown_missing", f"招聘记录缺发布日期；{detail}", evidence_ids(events),
                    {"in_window": 0, "jobs": 0, "latest": "", "records": len(groups)})
    return Fact(None, "unknown_missing", "招聘发布日期未返回", evidence_ids(events),
                {"in_window": 0, "jobs": 0, "latest": "", "records": 0})


def fact_hightech(index: EvidenceIndex, sid: str) -> Fact:
    events = index.field_events(sid, TAG, {"isHighTechEnterprise"})
    values = []
    for item in events:
        if item.get("status") not in ("observed", "zero"):
            continue
        values.append(norm_bool(item.get("raw_value")))
    if any(value is True for value in values):
        return Fact(True, "yes", "企业标签 isHighTechEnterprise=1", evidence_ids(events), {})
    if values and all(value is False for value in values):
        return Fact(False, "no_zero", "企业标签 isHighTechEnterprise=0", evidence_ids(events), {})
    if events:
        return Fact(None, "unknown_missing", "高新字段未返回（空不是0）", evidence_ids(events), {})
    cov = index.coverage_for(sid, TAG)
    flags = coverage_flags(cov)
    if flags["state"] == "not_queried":
        return Fact(None, "unknown_not_queried", "企业标签未查询", evidence_ids(events), {})
    if flags["state"] == "error":
        return Fact(None, "unknown_error", "企业标签查询错误", evidence_ids(events), {})
    return Fact(None, "unknown_missing", "高新标记未返回（空不是0）", evidence_ids(events), {})


def fact_investment(index: EvidenceIndex, sid: str) -> Fact:
    events = index.events_for(sid, INVEST)
    cov = index.coverage_for(sid, INVEST)
    flags = coverage_flags(cov)
    groups = group_records(events)
    total = first_number(index.roots(sid, INVEST, {"total"}))
    records: list[dict[str, Any]] = []
    for record_id, group in groups.items():
        name = ""
        status_text = ""
        status: Optional[bool] = None
        ratio = ""
        for item in group:
            tail = field_tail(text(item.get("source_field")))
            if tail == "name":
                name = text(item.get("raw_value")) or text(item.get("display_value"))
            elif tail == "operStatus":
                status_text = text(item.get("raw_value")) or text(item.get("display_value"))
                status = operating_status(status_text)
            elif tail == "ratio":
                ratio = text(item.get("raw_value")) or text(item.get("display_value"))
        if name:
            records.append({"name": name, "status": status, "status_text": status_text, "ratio": ratio})
    positives = [record for record in records if record["status"] is True]
    negatives = [record for record in records if record["status"] is False]
    unknown = [record for record in records if record["status"] is None]
    display_names = [record["name"] for record in records[:8]]
    detail = f"被投企业记录 {len(records)} 条"
    if total is not None:
        detail += f"；接口总数 {int(total)}"
    if records:
        detail += "；" + "、".join(display_names) + ("…" if len(records) > 8 else "")
    positive = (total is not None and total > 0) or bool(records)
    if positive:
        active_detail = f"；在营/存续被投 {len(positives)} 条" if positives else ""
        return Fact(True, "yes", detail + active_detail, evidence_ids(events),
                    {"total": total, "records": len(records), "active": len(positives),
                     "active_names": [record["name"] for record in positives],
                     "names": [record["name"] for record in records]})
    if total == 0:
        return Fact(False, "no_zero", "对外投资接口总数为 0", evidence_ids(events),
                    {"total": 0, "records": 0, "active": 0, "active_names": [], "names": []})
    if flags["state"] == "empty" and flags["conclusive"]:
        return Fact(False, "no_records", "对外投资空返回，无记录", evidence_ids(events),
                    {"total": total, "records": 0, "active": 0, "active_names": [], "names": []})
    if flags["state"] == "not_queried":
        return Fact(None, "unknown_not_queried", "对外投资未查询", evidence_ids(events),
                    {"total": total, "records": len(records), "active": 0, "active_names": [], "names": []})
    if flags["state"] == "error":
        return Fact(None, "unknown_error", "对外投资查询错误", evidence_ids(events),
                    {"total": total, "records": len(records), "active": 0, "active_names": [], "names": []})
    if flags["partial"]:
        return Fact(None, "unknown_partial", f"对外投资部分页；{detail}", evidence_ids(events),
                    {"total": total, "records": len(records), "active": 0, "active_names": [], "names": []})
    return Fact(None, "unknown_missing", "对外投资总数/记录未返回", evidence_ids(events),
                {"total": total, "records": len(records), "active": 0, "active_names": [], "names": []})


def fact_investment_active(index: EvidenceIndex, sid: str, investment: Fact) -> Fact:
    """Active invested company, kept separate from the investment existence test."""
    events = index.events_for(sid, INVEST)
    records = investment.data.get("active_names", [])
    if investment.value is False:
        return Fact(False, investment.state, "无对外投资记录，也没有在营被投企业", evidence_ids(events),
                    {"active": 0})
    if records:
        return Fact(True, "yes", f"在营/存续被投企业 {len(records)} 家：" + "、".join(records[:6]), evidence_ids(events),
                    {"active": len(records)})
    if not investment.data.get("records"):
        if investment.value is True:
            return Fact(None, "unknown_missing", "对外投资总数>0，但被投企业记录/状态未返回", evidence_ids(events),
                        {"active": 0})
        return Fact(None, investment.state, "被投企业记录未返回", evidence_ids(events), {"active": 0})
    # There are investment records but no explicit operating status.
    groups = group_records(events)
    statuses = [group_status(group) for group in groups.values()]
    if statuses and all(status is False for status in statuses):
        return Fact(False, "no_observed", "已见被投企业均非在营，未检到在营被投", evidence_ids(events),
                    {"active": 0})
    return Fact(None, "unknown_missing", "被投企业当前经营状态未返回", evidence_ids(events), {"active": 0})


def fact_promotion(index: EvidenceIndex, sid: str) -> Fact:
    events = index.events_for(sid, PROMOTION)
    cov = index.coverage_for(sid, PROMOTION)
    flags = coverage_flags(cov)
    sources_events = index.roots(sid, PROMOTION, {"prmtSources"})
    links_events = index.roots(sid, PROMOTION, {"prmtLinksNumber"})
    last_events = index.roots(sid, PROMOTION, {"lastPrmtTime"})
    sources = first_list(sources_events)
    links = first_number(links_events)
    last = first_text(last_events)
    sources_detail = "、".join(sources[:6]) if sources else "无"
    if len(sources or []) > 6:
        sources_detail += "…"
    detail = f"推广渠道：{sources_detail}"
    if links is not None:
        detail += f"；链接数 {int(links)}"
    if last:
        detail += f"；最后推广时间 {last}"
    if (sources and len(sources) > 0) or (links is not None and links > 0):
        return Fact(True, "yes", detail, evidence_ids(events),
                    {"sources": sources or [], "links": links, "last": last})
    if sources == [] and links == 0:
        return Fact(False, "no_zero", detail, evidence_ids(events),
                    {"sources": [], "links": 0, "last": last})
    if last and sources is None and links is None:
        return Fact(None, "unknown_missing", detail + "；渠道/链接未返回", evidence_ids(events),
                    {"sources": [], "links": None, "last": last})
    if sources == [] and links is None:
        return Fact(None, "unknown_missing", detail + "；链接数未返回", evidence_ids(events),
                    {"sources": [], "links": None, "last": last})
    if flags["state"] == "empty" and flags["conclusive"]:
        return Fact(False, "no_records", "推广情况空返回，无记录", evidence_ids(events),
                    {"sources": [], "links": None, "last": ""})
    if flags["state"] == "not_queried":
        return Fact(None, "unknown_not_queried", "推广情况未查询", evidence_ids(events),
                    {"sources": [], "links": None, "last": ""})
    if flags["state"] == "error":
        return Fact(None, "unknown_error", "推广情况查询错误", evidence_ids(events),
                    {"sources": [], "links": None, "last": ""})
    if flags["partial"]:
        return Fact(None, "unknown_partial", detail + "；部分页", evidence_ids(events),
                    {"sources": sources or [], "links": links, "last": last})
    return Fact(None, "unknown_missing", detail + "；渠道/链接未返回", evidence_ids(events),
                {"sources": sources or [], "links": links, "last": last})


def fact_domain(index: EvidenceIndex, sid: str) -> Fact:
    events = index.events_for(sid, DOMAIN)
    cov = index.coverage_for(sid, DOMAIN)
    flags = coverage_flags(cov)
    groups = group_records(events)
    total = first_number(index.roots(sid, DOMAIN, {"total"}))
    verified: list[dict[str, str]] = []
    flagged_no_id = 0
    home_yes = home_no = home_unknown = 0
    names: list[str] = []
    filings: set[str] = set()
    for record_id, group in groups.items():
        home: Optional[bool] = None
        name = ""
        url = ""
        filing = ""
        for item in group:
            tail = field_tail(text(item.get("source_field")))
            if tail == "isHomePage":
                if item.get("status") in ("observed", "zero"):
                    home = norm_bool(item.get("raw_value"))
            elif tail == "domainName":
                name = text(item.get("raw_value")) or text(item.get("display_value"))
            elif tail == "domainUrl":
                url = text(item.get("raw_value")) or text(item.get("display_value"))
            elif tail == "websiteRecord":
                filing = text(item.get("raw_value")) or text(item.get("display_value"))
        if name:
            names.append(name)
        if filing and filing.casefold() not in NULL_TOKENS:
            filings.add(filing)
        if home is True:
            home_yes += 1
            if name or url:
                verified.append({"name": name, "url": url, "filing": filing})
            else:
                flagged_no_id += 1
        elif home is False:
            home_no += 1
        else:
            home_unknown += 1
    detail = f"域名记录 {len(groups)} 条"
    if total is not None:
        detail += f"；接口总数 {int(total)}"
    if verified:
        domains = "、".join((item["name"] or item["url"]) for item in verified[:5])
        if len(verified) > 5:
            domains += "…"
        return Fact(True, "yes", detail + f"；明确标记官网 {len(verified)} 个：{domains}", evidence_ids(events),
                    {"total": total, "records": len(groups), "official": len(verified),
                     "official_domains": verified, "names": names, "filings": sorted(filings),
                     "home_yes": home_yes, "home_no": home_no, "home_unknown": home_unknown})
    if flagged_no_id:
        return Fact(None, "unknown_missing", detail + "；有官网标记但域名/网址未返回", evidence_ids(events),
                    {"total": total, "records": len(groups), "official": 0,
                     "official_domains": [], "names": names, "filings": sorted(filings),
                     "home_yes": home_yes, "home_no": home_no, "home_unknown": home_unknown})
    if groups and home_no == len(groups) and not flags["partial"]:
        if total is not None and total > len(groups):
            return Fact(None, "unknown_missing", detail + f"；总数 {int(total)} 大于已见记录，仍有未返回域名", evidence_ids(events),
                        {"total": total, "records": len(groups), "official": 0,
                         "official_domains": [], "names": names, "filings": sorted(filings),
                         "home_yes": 0, "home_no": home_no, "home_unknown": 0})
        return Fact(False, "no_observed", detail + "；已见域名均未标记为官网", evidence_ids(events),
                    {"total": total, "records": len(groups), "official": 0,
                     "official_domains": [], "names": names, "filings": sorted(filings),
                     "home_yes": 0, "home_no": home_no, "home_unknown": 0})
    if flags["state"] == "empty" and flags["conclusive"]:
        if total is not None and total > 0:
            return Fact(None, "unknown_missing", f"域名接口总数 {int(total)} 为正，但未返回记录", evidence_ids(events),
                        {"total": total, "records": 0, "official": 0, "official_domains": [], "names": [],
                         "filings": [], "home_yes": 0, "home_no": 0, "home_unknown": 0})
        return Fact(False, "no_records", "域名信息空返回，无记录", evidence_ids(events),
                    {"total": total, "records": 0, "official": 0, "official_domains": [], "names": [],
                     "filings": [], "home_yes": 0, "home_no": 0, "home_unknown": 0})
    if flags["state"] == "not_queried":
        return Fact(None, "unknown_not_queried", "域名信息未查询", evidence_ids(events),
                    {"total": total, "records": len(groups), "official": 0, "official_domains": [],
                     "names": names, "filings": sorted(filings), "home_yes": home_yes, "home_no": home_no,
                     "home_unknown": home_unknown})
    if flags["state"] == "error":
        return Fact(None, "unknown_error", "域名信息查询错误", evidence_ids(events),
                    {"total": total, "records": len(groups), "official": 0, "official_domains": [],
                     "names": names, "filings": sorted(filings), "home_yes": home_yes, "home_no": home_no,
                     "home_unknown": home_unknown})
    if flags["partial"]:
        return Fact(None, "unknown_partial", detail + "；部分页，未见官网标记不代表没有", evidence_ids(events),
                    {"total": total, "records": len(groups), "official": 0, "official_domains": [],
                     "names": names, "filings": sorted(filings), "home_yes": home_yes, "home_no": home_no,
                     "home_unknown": home_unknown})
    return Fact(None, "unknown_missing", detail + "；官网标记未返回", evidence_ids(events),
                {"total": total, "records": len(groups), "official": 0, "official_domains": [],
                 "names": names, "filings": sorted(filings), "home_yes": home_yes, "home_no": home_no,
                 "home_unknown": home_unknown})


SITE_FUNCTION_FIELDS = {
    "domainApplyTrial": "产品/试用",
    "domainSolution": "解决方案",
    "domainCustomerCase": "客户案例",
    "domainMerchant": "招商加盟",
}
SITE_OTHER_FIELDS = {
    "domainHttps": "HTTPS",
    "domainAppDownload": "App下载",
    "domainEnglishVersion": "英文版",
    "domainLogin": "注册登录",
    "domainStatsModule": "统计模块",
    "domainJoinUs": "加入我们",
}


def fact_website(index: EvidenceIndex, sid: str) -> Fact:
    events = index.events_for(sid, SITE)
    cov = index.coverage_for(sid, SITE)
    flags = coverage_flags(cov)
    functions: dict[str, Optional[bool]] = {}
    for field_name, label in SITE_FUNCTION_FIELDS.items():
        value: Optional[bool] = None
        for item in index.roots(sid, SITE, {field_name}):
            if item.get("status") in ("observed", "zero"):
                value = norm_bool(item.get("raw_value"))
                break
        functions[label] = value
    true_functions = [label for label, value in functions.items() if value is True]
    known = [value for value in functions.values() if value is not None]
    other_true: list[str] = []
    for field_name, label in SITE_OTHER_FIELDS.items():
        for item in index.roots(sid, SITE, {field_name}):
            if item.get("status") in ("observed", "zero") and norm_bool(item.get("raw_value")) is True:
                other_true.append(label)
                break
    phone = first_text(index.roots(sid, SITE, {"domain400Phone"}))
    services = first_list(index.roots(sid, SITE, {"domainServiceOnLineList" }))
    if phone:
        other_true.append("400电话")
    if services:
        other_true.append("在线客服")
    if true_functions:
        return Fact(True, "yes", "官网功能：" + "、".join(true_functions), evidence_ids(events),
                    {"functions": functions, "true_functions": true_functions,
                     "other": other_true, "function_true": len(true_functions)})
    if len(known) == len(functions):
        return Fact(False, "no_zero", "四项官网业务功能均明确为否", evidence_ids(events),
                    {"functions": functions, "true_functions": [], "other": other_true, "function_true": 0})
    if flags["state"] == "empty" and flags["conclusive"]:
        return Fact(False, "no_records", "企业官网信息空返回，无记录", evidence_ids(events),
                    {"functions": functions, "true_functions": [], "other": [], "function_true": 0})
    if flags["state"] == "not_queried":
        return Fact(None, "unknown_not_queried", "企业官网信息未查询", evidence_ids(events),
                    {"functions": functions, "true_functions": [], "other": other_true, "function_true": 0})
    if flags["state"] == "error":
        return Fact(None, "unknown_error", "企业官网信息查询错误", evidence_ids(events),
                    {"functions": functions, "true_functions": [], "other": other_true, "function_true": 0})
    if flags["partial"]:
        return Fact(None, "unknown_partial", "企业官网信息部分页", evidence_ids(events),
                    {"functions": functions, "true_functions": [], "other": other_true, "function_true": 0})
    return Fact(None, "unknown_missing", "官网功能模块未返回", evidence_ids(events),
                {"functions": functions, "true_functions": [], "other": other_true, "function_true": 0})


def fact_legal(index: EvidenceIndex, sid: str) -> Fact:
    events = index.events_for(sid, LEGAL)
    cov = index.coverage_for(sid, LEGAL)
    flags = coverage_flags(cov)
    groups = group_by_prefix(events)
    totals: dict[str, Optional[float]] = {}
    for field_name, label, _short in M_LEGAL_TOTALS:
        values = index.roots(sid, LEGAL, {field_name})
        totals[label] = first_number(values)
    records = {
        prefix: sum(1 for (group_prefix, _), group in groups.items() if group_prefix == prefix and group)
        for prefix in M_LEGAL_RECORDS
    }
    positive_cats = []
    for field_name, label, _short in M_LEGAL_TOTALS:
        total = totals.get(label)
        prefix = next((key for key, metric in M_LEGAL_RECORDS.items() if metric.replace("记录数", "") in label), "")
        count = records.get(prefix, 0)
        if (total is not None and total > 0) or count > 0:
            positive_cats.append(label)
    detail_parts = []
    for field_name, label, short in M_LEGAL_TOTALS:
        total = totals.get(label)
        prefix = next((key for key, metric in M_LEGAL_RECORDS.items() if short in metric or short in label), "")
        count = records.get(prefix, 0)
        total_label = "未返回" if total is None else str(int(total))
        detail_parts.append(f"{short} 总数{total_label}/记录{count}")
    detail = "；".join(detail_parts)
    has_events = bool(positive_cats)
    if has_events:
        return Fact(True, "yes", detail, evidence_ids(events),
                    {"totals": totals, "records": records, "positive_cats": positive_cats,
                     "enforcement": any(
                         (totals.get(label) or 0) > 0 or records.get(prefix, 0) > 0
                         for field_name, label, short in M_LEGAL_TOTALS
                         for prefix in ({"enforcementTotal": "enforcementList", "edTotal": "edList",
                                          "limitedTotal": "limitedList"}.get(field_name, ""),)
                         if prefix
                     )})
    known_totals = [value for value in totals.values() if value is not None]
    if known_totals and all(value == 0 for value in known_totals) and not any(records.values()):
        return Fact(False, "no_zero", "七类累计总数均明确为 0；" + detail, evidence_ids(events),
                    {"totals": totals, "records": records, "positive_cats": [], "enforcement": False})
    if flags["state"] == "empty" and flags["conclusive"]:
        return Fact(False, "no_records", "法律诉讼概况空返回，无记录", evidence_ids(events),
                    {"totals": totals, "records": records, "positive_cats": [], "enforcement": False})
    if flags["state"] == "not_queried":
        return Fact(None, "unknown_not_queried", "法律诉讼概况未查询", evidence_ids(events),
                    {"totals": totals, "records": records, "positive_cats": [], "enforcement": False})
    if flags["state"] == "error":
        return Fact(None, "unknown_error", "法律诉讼概况查询错误", evidence_ids(events),
                    {"totals": totals, "records": records, "positive_cats": [], "enforcement": False})
    if flags["partial"]:
        return Fact(None, "unknown_partial", "法律诉讼概况部分页；" + detail, evidence_ids(events),
                    {"totals": totals, "records": records, "positive_cats": [], "enforcement": False})
    return Fact(None, "unknown_missing", "法律诉讼各类总数未返回；" + detail, evidence_ids(events),
                {"totals": totals, "records": records, "positive_cats": [], "enforcement": False})


def fact_anomaly(index: EvidenceIndex, sid: str) -> Fact:
    events = index.events_for(sid, ANOMALY)
    cov = index.coverage_for(sid, ANOMALY)
    flags = coverage_flags(cov)
    groups = group_by_prefix(events)
    count = first_number(index.roots(sid, ANOMALY, {"anomalyCount"}))
    records = sum(1 for (prefix, _), group in groups.items() if prefix == "anomalyList" and group)
    reasons: list[str] = []
    removed = 0
    unremoved_observed = 0
    for (prefix, _), group in groups.items():
        if prefix != "anomalyList":
            continue
        remove_date = ""
        create_reason = ""
        for item in group:
            tail = field_tail(text(item.get("source_field")))
            if tail == "removeDate" and item.get("status") in ("observed", "zero"):
                remove_date = text(item.get("raw_value")) or text(item.get("display_value"))
            elif tail == "createReason":
                create_reason = text(item.get("raw_value")) or text(item.get("display_value"))
        if remove_date:
            removed += 1
        else:
            unremoved_observed += 1
        if create_reason:
            reasons.append(create_reason)
    detail = f"异常总数 {int(count) if count is not None else '未返回'}；记录 {records} 条"
    if removed:
        detail += f"；有移出日期 {removed} 条"
    if unremoved_observed:
        detail += f"；未载移出日期 {unremoved_observed} 条"
    if reasons:
        detail += "；原因 " + "、".join(reasons[:2])
    if (count is not None and count > 0) or records:
        return Fact(True, "yes", detail, evidence_ids(events),
                    {"count": count, "records": records, "removed": removed,
                     "unremoved": unremoved_observed, "reasons": reasons})
    if count == 0:
        return Fact(False, "no_zero", detail, evidence_ids(events),
                    {"count": 0, "records": 0, "removed": 0, "unremoved": 0, "reasons": []})
    if flags["state"] == "empty" and flags["conclusive"]:
        return Fact(False, "no_records", "经营异常空返回，无记录", evidence_ids(events),
                    {"count": None, "records": 0, "removed": 0, "unremoved": 0, "reasons": []})
    if flags["state"] == "not_queried":
        return Fact(None, "unknown_not_queried", "经营异常未查询", evidence_ids(events),
                    {"count": count, "records": records, "removed": removed,
                     "unremoved": unremoved_observed, "reasons": reasons})
    if flags["state"] == "error":
        return Fact(None, "unknown_error", "经营异常查询错误", evidence_ids(events),
                    {"count": count, "records": records, "removed": removed,
                     "unremoved": unremoved_observed, "reasons": reasons})
    if flags["partial"]:
        return Fact(None, "unknown_partial", detail + "；部分页", evidence_ids(events),
                    {"count": count, "records": records, "removed": removed,
                     "unremoved": unremoved_observed, "reasons": reasons})
    return Fact(None, "unknown_missing", "经营异常数量未返回；" + detail, evidence_ids(events),
                {"count": count, "records": records, "removed": removed,
                 "unremoved": unremoved_observed, "reasons": reasons})


def fact_tag_anomaly(index: EvidenceIndex, sid: str) -> Fact:
    events = index.field_events(sid, TAG, {"isAnomaly"})
    values = []
    for item in events:
        if item.get("status") in ("observed", "zero"):
            values.append(norm_bool(item.get("raw_value")))
    if any(value is True for value in values):
        return Fact(True, "yes", "企业标签 isAnomaly=是", evidence_ids(events), {})
    if values and all(value is False for value in values):
        return Fact(False, "no_zero", "企业标签 isAnomaly=否", evidence_ids(events), {})
    return Fact(None, "unknown_missing", "企业标签 isAnomaly 未返回", evidence_ids(events), {})


def segment_fact(profile: Mapping[str, Any], industry: str, size_label: str) -> Fact:
    l1 = text(profile.get("industry_l1")) or text(profile.get("industry"))
    size = text(profile.get("size"))
    if not l1 or l1 == "未知":
        return Fact(None, "unknown_missing", "国标门类未返回", (), {"industry": l1, "size": size})
    if size not in STANDARD_SIZES:
        return Fact(None, "unknown_missing", f"规模口径非标准四档：{size or '未返回'}", (), {"industry": l1, "size": size})
    value = l1 == industry and size == size_label
    state = "yes" if value else "no_observed"
    return Fact(value, state, f"{l1} / {size}", (), {"industry": l1, "size": size})


def build_rules(facts: Mapping[str, Fact]) -> dict[str, Rule]:
    return {
        "prior_branch_age": Rule(
            "prior_branch_age", "原1", "成熟分支（在营分支＋成立≥10年）", "prior",
            [("在营分支", facts["branch"]), ("成立≥10年", facts["age"])],
            "分支回款由当地归集还是上划总部？哪些支出由分公司账户支付、哪些由总部统一支付？",
            "分支存在/在营不等于账户在本行；成立年限不是连续经营、偿债能力或存款余额的证明。",
            "上一轮三条经营方式之一：第一页可核实在营/存续分支，且成立满10年。",
        ),
        "prior_patent_hiring": Rule(
            "prior_patent_hiring", "原2", "专利＋招聘（累计专利＞0＋2024–25有日期招聘）", "prior",
            [("累计专利>0", facts["patent"]), ("2024–25有招聘", facts["hiring"])],
            "研发、项目验收回款与日常开支是否分账户管理？工资、采购与客户回款分别经哪个主体结算？",
            "专利类型不跨类相加；招聘记录不等于净增员、采购预算或经营质量。",
            "上一轮三条经营方式之一：累计专利任一类型明确正数，且2024–25至少一条有日期招聘。",
        ),
        "prior_hightech_patent": Rule(
            "prior_hightech_patent", "原3", "高新＋专利（明确高新标记＋累计专利＞0）", "prior",
            [("高新标记", facts["hightech"]), ("累计专利>0", facts["patent"])],
            "研发/知识产权投入与验收回款是否分账户管理？政府补助、研发费用和主营回款如何区分？",
            "高新标记是资格标签，不等于研发投入强度、产品收入或回款能力。",
            "上一轮三条经营方式之一：企业标签明确高新技术=1，且累计专利任一类型明确正数。",
        ),
        "segment_mid_wholesale": Rule(
            "segment_mid_wholesale", "旧画像1", "中型批发零售", "prior_segment",
            [("行业＋规模", segment_fact({}, "批发和零售业", "中型企业"))],
            "已有画像：先核对当初选择本行的原因；不重新评级。",
            "仅复算上一轮行业×规模画像，不是质量排名，也不推断当前需求。",
            "上一轮三条行业规模画像之一：国标门类=批发和零售业，规模=中型企业。",
        ),
        "segment_mid_business": Rule(
            "segment_mid_business", "旧画像2", "中型商务服务", "prior_segment",
            [("行业＋规模", segment_fact({}, "租赁和商务服务业", "中型企业"))],
            "已有画像：先核对当初选择本行的原因；不重新评级。",
            "仅复算上一轮行业×规模画像，不是质量排名，也不推断当前需求。",
            "上一轮三条行业规模画像之一：国标门类=租赁和商务服务业，规模=中型企业。",
        ),
        "segment_large_research": Rule(
            "segment_large_research", "旧画像3", "大型科研技术服务", "prior_segment",
            [("行业＋规模", segment_fact({}, "科学研究和技术服务业", "大型企业"))],
            "已有画像：先核对当初选择本行的原因；不重新评级。",
            "仅复算上一轮行业×规模画像，不是质量排名，也不推断当前需求。",
            "上一轮三条行业规模画像之一：国标门类=科学研究和技术服务业，规模=大型企业。",
        ),
        "new_invest_branch": Rule(
            "new_invest_branch", "新1", "对外投资＋在营分支", "new",
            [("有对外投资", facts["investment"]), ("在营分支", facts["branch"])],
            "被投企业与母/分公司之间的资金如何归集、调度和对账？投资款与经营回款是否分账户？",
            "对外投资不是存款、授信或归集账户；被投企业成立日不是投资发生日；分支在营不等于账户在本行。",
            "对外投资接口总数>0或已见被投企业记录，且分支记录中至少一条明确在营/存续。",
        ),
        "new_invest_age": Rule(
            "new_invest_age", "新2", "对外投资＋成立≥10年", "new",
            [("有对外投资", facts["investment"]), ("成立≥10年", facts["age"])],
            "成立年限已核实；对外投资资金来自哪个主体、分红/退出资金如何回流？",
            "成立年限与对外投资同现不等于投资回报、可归集资金或存款余额。",
            "对外投资接口总数>0或已见被投企业记录，且成立日期满10年。",
        ),
        "new_promotion_domain": Rule(
            "new_promotion_domain", "新3", "推广＋明确官网标记", "new",
            [("推广渠道/链接", facts["promotion"]), ("官网标记", facts["domain"])],
            "官网由哪个主体运营、在哪些渠道投放？推广费用与销售收款如何结算？",
            "官网标记/推广链接不等于归属已核验、投放费用、获客量或收款账户；未标记域名不等于不属于该企业。",
            "推广渠道非空或推广链接数>0，且域名信息中 isHomePage 明确标记为官网（1/是/官网）。",
        ),
        "new_site_patent": Rule(
            "new_site_patent", "新4", "官网业务功能＋专利", "new_observed",
            [("官网业务功能", facts["website_function"]), ("累计专利>0", facts["patent"])],
            "官网案例/产品/方案/招商由谁维护？专利投入形成的产品收入和回款节奏如何？",
            "官网功能模块是页面事实，不等于产品销量、收入或采购意向；仅作观察，不进入三条可报告组合。",
            "企业官网信息中产品/试用、解决方案、客户案例、招商加盟任一明确为是，且累计专利正数。",
        ),
    }


def distribute_split(subject_ids: Sequence[str], salt: str) -> tuple[dict[str, str], dict[str, int]]:
    ordered = sorted(subject_ids, key=lambda sid: hashlib.sha256(f"{salt}|{sid}".encode("utf-8")).hexdigest())
    half = len(ordered) // 2
    discovery = ordered[:half]
    validation = ordered[half:]
    labels = {sid: "发现" for sid in discovery}
    labels.update({sid: "复核" for sid in validation})
    ranks = {sid: index + 1 for index, sid in enumerate(ordered)}
    return labels, ranks


def build_subjects(report: Mapping[str, Any], index: EvidenceIndex, as_of: date, salt: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    core = report.get("core_analysis") or {}
    profiles = [p for p in core.get("profiles", []) if isinstance(p, Mapping)]
    mappings = [m for m in core.get("mappings", []) if isinstance(m, Mapping)]
    profile_by_sid = {text(p.get("subject_id")): p for p in profiles if text(p.get("subject_id"))}
    mapping_by_sid: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in mappings:
        sid = text(item.get("subject_id"))
        if sid:
            mapping_by_sid[sid].append(item)
    subject_ids = list(profile_by_sid)
    for sid in mapping_by_sid:
        if sid and sid not in profile_by_sid:
            subject_ids.append(sid)
    # Keep only confirmed/resolved subjects; mappings without a profile are
    # retained only when the mapping outcome is matched.
    if not subject_ids:
        raise SystemExit("报告中没有任何已确认主体。")

    rows: list[dict[str, Any]] = []
    for sid in subject_ids:
        profile = dict(profile_by_sid.get(sid) or {})
        mapped = sorted(mapping_by_sid.get(sid, []), key=lambda m: integer(m.get("source_row_number")) or 10**9)
        if not profile:
            if not mapped or text(mapped[0].get("outcome")) not in ("matched", "duplicate"):
                continue
            profile = {
                "subject_id": sid,
                "enterprise_name": text(mapped[0].get("enterprise_name")),
                "social_credit_code": text(mapped[0].get("social_credit_code")),
                "resolution_status": "confirmed",
            }
        status = text(profile.get("resolution_status"))
        if status and status not in ("confirmed", "matched", "resolved"):
            continue
        submitted = []
        for item in mapped:
            name = text(item.get("enterprise_name"))
            if name and name not in submitted:
                submitted.append(name)
        name = text(profile.get("enterprise_name")) or (submitted[0] if submitted else "")
        row_number = min((integer(item.get("source_row_number")) or 10**9) for item in mapped) if mapped else 10**6 + len(rows)
        facts = {
            "branch": fact_branch(index, sid),
            "age": fact_age(profile, as_of),
            "patent": fact_patent(index, sid),
            "hiring": fact_hiring(index, sid),
            "hightech": fact_hightech(index, sid),
            "investment": fact_investment(index, sid),
            "promotion": fact_promotion(index, sid),
            "domain": fact_domain(index, sid),
            "website_function": fact_website(index, sid),
            "legal": fact_legal(index, sid),
            "anomaly": fact_anomaly(index, sid),
            "tag_anomaly": fact_tag_anomaly(index, sid),
        }
        facts["investment_active"] = fact_investment_active(index, sid, facts["investment"])
        # The segment facts depend on the actual profile; rebuild the three
        # segment rules after the generic placeholders.
        rules = build_rules(facts)
        rules["segment_mid_wholesale"].conditions = [("行业＋规模", segment_fact(profile, "批发和零售业", "中型企业"))]
        rules["segment_mid_business"].conditions = [("行业＋规模", segment_fact(profile, "租赁和商务服务业", "中型企业"))]
        rules["segment_large_research"].conditions = [("行业＋规模", segment_fact(profile, "科学研究和技术服务业", "大型企业"))]
        industry_l1 = text(profile.get("industry_l1")) or text(profile.get("industry"))
        rows.append({
            "subject_id": sid,
            "row_number": row_number,
            "submitted": "；".join(submitted) if submitted else name,
            "name": name,
            "code": text(profile.get("social_credit_code")),
            "city": text(profile.get("city")),
            "industry_l1": industry_l1,
            "industry_l2": text(profile.get("industry_l2")),
            "size": text(profile.get("size")),
            "found_time": text(profile.get("found_time")),
            "facts": facts,
            "rules": rules,
        })
    rows.sort(key=lambda row: (row["row_number"], row["name"]))
    if not rows:
        raise SystemExit("报告中没有任何已确认主体。")
    labels, ranks = distribute_split([row["subject_id"] for row in rows], salt)
    prior_keys = ("prior_branch_age", "prior_patent_hiring", "prior_hightech_patent",
                  "segment_mid_wholesale", "segment_mid_business", "segment_large_research")
    new_keys = ("new_invest_branch", "new_invest_age", "new_promotion_domain")
    for row in rows:
        row["split"] = labels.get(row["subject_id"], "复核")
        row["split_rank"] = ranks.get(row["subject_id"], 0)
        row["prior_hit"] = any(row["rules"][key].hit for key in prior_keys)
        row["prior_known"] = all(row["rules"][key].state != "待补证" for key in prior_keys)
        row["prior_operating_hit"] = any(row["rules"][key].hit for key in prior_keys[:3])
        row["prior_segment_hit"] = any(row["rules"][key].hit for key in prior_keys[3:])
        row["new_keys_hit"] = [key for key in new_keys if row["rules"][key].hit]
        row["new_hit"] = bool(row["new_keys_hit"])
        row["n4_hit"] = row["rules"]["new_site_patent"].hit
        row["new_any4"] = row["new_hit"] or row["n4_hit"]
        row["new_only"] = row["new_hit"] and not row["prior_hit"]
        row["new_only_confirmed"] = row["new_only"] and row["prior_known"]
    context = build_context(core, rows)
    return rows, context


def _top_distribution(distributions: Sequence[Mapping[str, Any]], dimension: str) -> list[Mapping[str, Any]]:
    items = [
        item for item in distributions
        if text(item.get("dimension")) == dimension and text(item.get("value")) not in ("", "未知")
    ]
    items.sort(key=lambda item: (-(number(item.get("H")) or 0), -(number(item.get("K")) or 0), text(item.get("value"))))
    return items


def build_context(core: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    distributions = [d for d in core.get("distributions", []) if isinstance(d, Mapping)]
    city_items = _top_distribution(distributions, "city")
    size_items = _top_distribution(distributions, "size")
    industry_items = _top_distribution(distributions, "industry_l1")
    if not city_items:
        counts = Counter(row["city"] for row in rows if row["city"] and row["city"] != "未知")
        city_items = [{"value": name, "H": count, "K": len(counts)}
                      for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))]
    if not size_items:
        counts = Counter(row["size"] for row in rows if row["size"] in STANDARD_SIZES)
        size_items = [{"value": name, "H": count, "K": sum(counts.values())}
                      for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))]
    if not industry_items:
        counts = Counter(row["industry_l1"] for row in rows if row["industry_l1"] and row["industry_l1"] != "未知")
        industry_items = [{"value": name, "H": count, "K": len(rows) - sum(1 for r in rows if not r["industry_l1"] or r["industry_l1"] == "未知")}
                          for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))]
    city = city_items[0] if city_items else {}
    size = size_items[0] if size_items else {}
    industries = industry_items[:3]
    city_text = f"{text(city.get('value'))} {integer(city.get('H')) or 0}/{integer(city.get('K')) or n}" if city else "注册地未知"
    size_text = f"{text(size.get('value'))} {integer(size.get('H')) or 0}/{integer(size.get('K')) or n}" if size else "规模未知"
    industry_text = "、".join(
        f"{text(item.get('value'))} {integer(item.get('H')) or 0}/{integer(item.get('K')) or n}"
        for item in industries
    ) or "国标门类未知"
    return {
        "n": n,
        "city": city_text,
        "size": size_text,
        "industries": industry_text,
        "line": f"{n}个已确权名单主体（{SCOPE_NOTE}）；注册地 Top1 {city_text}；规模 Top1 {size_text}；国标门类前三 {industry_text}。",
        "top_city": text(city.get("value")),
        "top_size": text(size.get("value")),
        "top_industries": [text(item.get("value")) for item in industries],
    }


def rule_stats(rows: Sequence[Mapping[str, Any]], key: str, prior_ids: set[str]) -> RuleStats:
    hits = [row for row in rows if row["rules"][key].hit]
    both = [row for row in rows if row["rules"][key].both_known]
    miss = [row for row in rows if row["rules"][key].state == "未命中"]
    pending = [row for row in rows if row["rules"][key].state == "待补证"]
    sectors = sorted({row["industry_l1"] for row in hits if row["industry_l1"] and row["industry_l1"] != "未知"})
    return RuleStats(
        rule=rows[0]["rules"][key] if rows else Rule(key, "", "", "", [], "", "", ""),
        hit=[row["subject_id"] for row in hits],
        both_known=[row["subject_id"] for row in both],
        pending=[row["subject_id"] for row in pending],
        miss=[row["subject_id"] for row in miss],
        discovery_hits=[row["subject_id"] for row in hits if row["split"] == "发现"],
        validation_hits=[row["subject_id"] for row in hits if row["split"] == "复核"],
        sectors=sectors,
        overlap_prior=[row["subject_id"] for row in hits if row["subject_id"] in prior_ids],
        beyond_prior=[row["subject_id"] for row in hits if row["subject_id"] not in prior_ids],
        beyond_prior_confirmed=[row["subject_id"] for row in hits if row["subject_id"] not in prior_ids and row["prior_known"]],
    )


def coverage_stats(index: EvidenceIndex, rows: Sequence[Mapping[str, Any]], pid: str) -> dict[str, Any]:
    counts = Counter()
    partial = 0
    for row in rows:
        cov = index.coverage_for(row["subject_id"], pid)
        flags = coverage_flags(cov)
        counts[flags["state"] or "no_coverage"] += 1
        if flags["partial"]:
            partial += 1
    return {
        "covered": counts.get("covered", 0),
        "empty": counts.get("empty", 0),
        "not_queried": counts.get("not_queried", 0),
        "error": counts.get("error", 0),
        "not_applicable": counts.get("not_applicable", 0),
        "no_coverage": counts.get("no_coverage", 0),
        "partial": partial,
        "evidence_rows": sum(index.evidence_count(row["subject_id"], pid) for row in rows),
    }


def metric_summary(index: EvidenceIndex, pid: str, metric: str) -> dict[str, Any]:
    row = index.topic_summary(pid, metric) or {}
    return {
        "metric": metric,
        "value": row.get("value"),
        "unit": text(row.get("unit")),
        "H": integer(row.get("H")),
        "K": integer(row.get("K")),
        "N": integer(row.get("N")),
        "unknown_count": integer(row.get("unknown_count")),
        "period": text(row.get("period")),
        "source_field": text(row.get("source_field")),
    }


def summarize(
    report: Mapping[str, Any],
    index: EvidenceIndex,
    rows: Sequence[Mapping[str, Any]],
    context: Mapping[str, Any],
    as_of: date,
    salt: str,
    input_path: Path,
    input_digest: str,
) -> dict[str, Any]:
    prior_keys = ("prior_branch_age", "prior_patent_hiring", "prior_hightech_patent",
                  "segment_mid_wholesale", "segment_mid_business", "segment_large_research")
    new_keys = ("new_invest_branch", "new_invest_age", "new_promotion_domain")
    prior_ids = {row["subject_id"] for row in rows if row["prior_hit"]}
    new_ids = {row["subject_id"] for row in rows if row["new_hit"]}
    new_any4_ids = {row["subject_id"] for row in rows if row["new_any4"]}
    new_only_ids = new_ids - prior_ids
    new_only_confirmed = {row["subject_id"] for row in rows if row["new_only_confirmed"]}
    stats = {key: rule_stats(rows, key, prior_ids) for key in (*prior_keys, *new_keys, "new_site_patent")}
    combined_ids = prior_ids | new_ids
    beyond_split = Counter(row["split"] for row in rows if row["subject_id"] in new_only_ids)
    n4_sectors = stats["new_site_patent"].sectors

    digital_official = {row["subject_id"] for row in rows if row["facts"]["domain"].value is True}
    digital_promotion = {row["subject_id"] for row in rows if row["facts"]["promotion"].value is True}
    digital_function = {row["subject_id"] for row in rows if row["facts"]["website_function"].value is True}
    digital_both = digital_official & digital_promotion
    digital_function_promotion = digital_function & digital_promotion
    digital_official_function = digital_official & digital_function

    legal_any = {row["subject_id"] for row in rows if row["facts"]["legal"].value is True}
    legal_enforcement = {
        row["subject_id"] for row in rows
        if row["facts"]["legal"].data.get("enforcement")
    }
    anomaly_any = {row["subject_id"] for row in rows if row["facts"]["anomaly"].value is True}
    anomaly_record_subjects = {
        row["subject_id"] for row in rows if (row["facts"]["anomaly"].data.get("records") or 0) > 0
    }
    tag_anomaly = {row["subject_id"] for row in rows if row["facts"]["tag_anomaly"].value is True}
    prior_operating_union = {
        row["subject_id"] for row in rows
        if any(row["rules"][key].hit for key in prior_keys[:3])
    }
    prior_segment_union = {
        row["subject_id"] for row in rows
        if any(row["rules"][key].hit for key in prior_keys[3:])
    }

    quality_products = (
        (INVEST, "investment"), (PROMOTION, "promotion"), (DOMAIN, "domain"),
        (SITE, "website_function"), (LEGAL, "legal"), (ANOMALY, "anomaly"),
        (BRANCH, "branch"), (HIRING, "hiring"), (PATENT, "patent"), (TAG, "hightech"),
    )
    quality = []
    for pid, fact_key in quality_products:
        cov = coverage_stats(index, rows, pid)
        zero = sum(1 for row in rows if row["facts"][fact_key].state == "no_zero")
        no_records = sum(1 for row in rows if row["facts"][fact_key].state == "no_records")
        quality.append({
            "product_id": pid,
            "product": PRODUCT_NAME.get(pid, pid),
            "topic": PRODUCT_TOPIC.get(pid, ""),
            **cov,
            "zero_subjects": zero,
            "no_record_subjects": no_records,
            "topic_H": integer((index.topic_summary(pid, "专题覆盖") or {}).get("H")),
        })

    legal_totals = [metric_summary(index, LEGAL, label) for _field, label, _short in M_LEGAL_TOTALS]
    legal_records = [metric_summary(index, LEGAL, label) for label in M_LEGAL_RECORDS.values()]
    domain_metrics = {
        "official_domains": metric_summary(index, DOMAIN, M_DOMAIN_OFFICIAL_COUNT),
        "related_domains": metric_summary(index, DOMAIN, M_DOMAIN_RELATED_COUNT),
        "filed_domains": metric_summary(index, DOMAIN, M_DOMAIN_FILING_COUNT),
    }
    investment_metrics = {
        "total": metric_summary(index, INVEST, M_INVEST_TOTAL),
        "companies": metric_summary(index, INVEST, M_INVEST_COMPANIES),
    }
    promotion_metrics = {
        "sources": metric_summary(index, PROMOTION, M_PROMO_SOURCES),
        "links": metric_summary(index, PROMOTION, M_PROMO_LINKS),
        "last": metric_summary(index, PROMOTION, M_PROMO_LAST),
    }
    anomaly_metric = metric_summary(index, ANOMALY, M_ANOMALY_TOTAL)
    site_metrics = {label: metric_summary(index, SITE, metric) for field_name, metric in M_SITE_FUNCTIONS.items()
                    for label in (SITE_FUNCTION_FIELDS.get(field_name, field_name),)}

    summary = {
        "schema": "seed_operating_brief/1",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "input": {"path": str(input_path), "digest": input_digest, "as_of": as_of.isoformat()},
        "scope": context["line"],
        "n": len(rows),
        "salt": salt,
        "split": {
            "method": SPLIT_LABEL.replace("<salt>", salt),
            "discovery": [row["subject_id"] for row in rows if row["split"] == "发现"],
            "validation": [row["subject_id"] for row in rows if row["split"] == "复核"],
            "discovery_count": sum(1 for row in rows if row["split"] == "发现"),
            "validation_count": sum(1 for row in rows if row["split"] == "复核"),
        },
        "context": dict(context),
        "prior_union": {
            "count": len(prior_ids),
            "operating_count": len(prior_operating_union),
            "segment_count": len(prior_segment_union),
            "subject_ids": [row["subject_id"] for row in rows if row["subject_id"] in prior_ids],
        },
        "new_union": {
            "count": len(new_ids),
            "subject_ids": [row["subject_id"] for row in rows if row["subject_id"] in new_ids],
        },
        "new_any4": {
            "count": len(new_any4_ids),
            "subject_ids": [row["subject_id"] for row in rows if row["subject_id"] in new_any4_ids],
        },
        "beyond_prior": {
            "count": len(new_only_ids),
            "confirmed_count": len(new_only_confirmed),
            "subject_ids": [row["subject_id"] for row in rows if row["subject_id"] in new_only_ids],
            "confirmed_ids": [row["subject_id"] for row in rows if row["subject_id"] in new_only_confirmed],
            "split": {"发现": beyond_split.get("发现", 0), "复核": beyond_split.get("复核", 0)},
            "rows": [
                {
                    "subject_id": row["subject_id"],
                    "row_number": row["row_number"],
                    "enterprise_name": row["name"],
                    "industry_l1": row["industry_l1"],
                    "rules": [row["rules"][key].code for key in new_keys if row["rules"][key].hit],
                    "prior_known": row["prior_known"],
                }
                for row in rows if row["subject_id"] in new_only_ids
            ],
        },
        "combined_union": {
            "count": len(combined_ids),
            "subject_ids": [row["subject_id"] for row in rows if row["subject_id"] in combined_ids],
        },
        "outside_combined": len(rows) - len(combined_ids),
        "rules": {
            key: {
                "code": value.rule.code,
                "name": value.rule.name,
                "family": value.rule.family,
                "state": value.rule.state,
                "conditions": value.rule.condition_summary,
                "definition": value.rule.definition,
                "prompt": value.rule.prompt,
                "boundary": value.rule.boundary,
                "hit_count": len(value.hit),
                "both_known_count": len(value.both_known),
                "pending_count": len(value.pending),
                "miss_count": len(value.miss),
                "hit_ids": value.hit,
                "both_known_ids": value.both_known,
                "pending_ids": value.pending,
                "miss_ids": value.miss,
                "discovery_hits": value.discovery_hits,
                "validation_hits": value.validation_hits,
                "sectors": value.sectors,
                "threshold_met": value.threshold_met,
                "threshold_label": value.threshold_label,
                "overlap_prior": value.overlap_prior,
                "beyond_prior": value.beyond_prior,
                "beyond_prior_confirmed": value.beyond_prior_confirmed,
            }
            for key, value in stats.items()
        },
        "new_site_patent": {
            "hit_count": len(stats["new_site_patent"].hit),
            "sectors": n4_sectors,
            "reportable": False,
            "note": f"单列的备选组合，命中 {len(stats['new_site_patent'].hit)} 家、跨 {len(n4_sectors)} 个已知行业门类；不计入三条固定对照规则。",
        },
        "digital": {
            "official_domain_subjects": len(digital_official),
            "promotion_subjects": len(digital_promotion),
            "both_subjects": len(digital_both),
            "website_function_subjects": len(digital_function),
            "function_promotion_subjects": len(digital_function_promotion),
            "official_domain_function_subjects": len(digital_official_function),
            "official_domains": domain_metrics["official_domains"],
            "related_domains": domain_metrics["related_domains"],
            "filed_domains": domain_metrics["filed_domains"],
            "promotion_links": promotion_metrics["links"],
            "promotion_sources": promotion_metrics["sources"],
            "last_promotion": promotion_metrics["last"],
            "investment_total": investment_metrics["total"],
            "investment_companies": investment_metrics["companies"],
        },
        "legal_context": {
            "legal_event_subjects": len(legal_any),
            "enforcement_subjects": len(legal_enforcement),
            "anomaly_event_subjects": len(anomaly_any),
            "anomaly_record_subjects": len(anomaly_record_subjects),
            "tag_anomaly_subjects": len(tag_anomaly),
            "legal_anomaly_overlap": len(legal_any & anomaly_any),
            "legal_tag_anomaly_overlap": len(legal_any & tag_anomaly),
            "legal_totals": legal_totals,
            "legal_records": legal_records,
            "anomaly": anomaly_metric,
            "site_functions": site_metrics,
            "note": "七类诉讼/执行总数分别列示、不相加；法律事件与经营异常分别是事实记录，不构成风险评分或低价值判断。",
        },
        "quality": quality,
        "source": {
            "title": text(report.get("title")),
            "business": text((report.get("subject") or {}).get("business")),
            "period": text((report.get("subject") or {}).get("period")),
            "snapshot_id": text((report.get("subject") or {}).get("snapshot_id")),
            "run_key": text((report.get("subject") or {}).get("run_key")),
            "product_count": len(PRODUCTS),
        },
    }
    return summary


def audit_payload(summary: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    rules = {}
    for key, item in summary["rules"].items():
        rules[key] = {
            "code": item["code"],
            "name": item["name"],
            "family": item["family"],
            "conditions": item["conditions"],
            "definition": item["definition"],
            "hit_count": item["hit_count"],
            "both_known_count": item["both_known_count"],
            "pending_count": item["pending_count"],
            "miss_count": item["miss_count"],
            "hit_ids": item["hit_ids"],
            "discovery_hits": item["discovery_hits"],
            "validation_hits": item["validation_hits"],
            "sectors": item["sectors"],
            "threshold_met": item["threshold_met"],
            "overlap_prior_ids": item["overlap_prior"],
            "beyond_prior_ids": item["beyond_prior"],
            "beyond_prior_confirmed_ids": item["beyond_prior_confirmed"],
        }
    return {
        "schema": "seed_operating_brief_audit/1",
        "generated_at": summary["generated_at"],
        "scope": summary["scope"],
        "n": summary["n"],
        "input": summary["input"],
        "salt": summary["salt"],
        "split": summary["split"],
        "prior_union": summary["prior_union"],
        "new_union": summary["new_union"],
        "new_any4": summary["new_any4"],
        "beyond_prior": summary["beyond_prior"],
        "combined_union": summary["combined_union"],
        "outside_combined": summary["outside_combined"],
        "rules": rules,
        "new_site_patent": summary["new_site_patent"],
        "digital": summary["digital"],
        "legal_context": summary["legal_context"],
        "quality": summary["quality"],
    }


CSS = """
@page { size: A4; margin: 10mm 10mm 9mm; }
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body {
  color: #17202a; background: #fff;
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  font-size: 9.0pt; line-height: 1.38;
}
.page { page-break-after: always; }
.page:last-child { page-break-after: auto; }
.kicker { color: #486581; font-size: 7.6pt; letter-spacing: .12em; text-transform: uppercase; margin-bottom: 1.6mm; }
h1 { font-size: 17pt; line-height: 1.16; margin: 0 0 1.6mm; color: #0b2540; letter-spacing: -.02em; }
h2 { font-size: 11pt; margin: 3.2mm 0 1.4mm; color: #0b2540; border-left: 3.2pt solid #1f6feb; padding-left: 2.2mm; }
h3 { font-size: 9.6pt; margin: 0 0 1mm; color: #0b2540; }
p { margin: 0 0 1.3mm; }
.context { font-size: 9.6pt; color: #243b53; background: #eef4fb; border: 1px solid #d7e3f1; border-radius: 2mm; padding: 2.2mm 2.6mm; margin: 0 0 2mm; }
.meta { color: #52667a; font-size: 8pt; }
.notice { border-left: 3pt solid #d97706; background: #fff8ed; padding: 2mm 2.6mm; margin: 2mm 0 2.4mm; color: #5c3b00; font-size: 8.4pt; }
.kpis { display: flex; gap: 2mm; margin: 2mm 0 1mm; }
.kpi { flex: 1; border: 1px solid #d9e2ec; border-radius: 1.6mm; padding: 1.8mm 2mm; background: #fbfdff; }
.kpi b { display: block; font-size: 15pt; line-height: 1.05; color: #0b2540; }
.kpi span { display: block; font-size: 7.3pt; color: #52667a; margin-top: .6mm; }
table { width: 100%; border-collapse: collapse; table-layout: fixed; }
th { background: #0f2d4a; color: #fff; font-weight: 600; font-size: 7.3pt; padding: 1.6mm 1.3mm; text-align: left; vertical-align: bottom; }
td { border-bottom: 1px solid #d9e2ec; padding: 1.15mm 1.2mm; vertical-align: top; font-size: 7.7pt; }
tr:nth-child(even) td { background: #f7fafc; }
.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.center { text-align: center; }
.mono { font-family: "SFMono-Regular", Menlo, Consolas, monospace; font-size: 6.9pt; word-break: break-all; }
.tag { display: inline-block; padding: .2mm 1.1mm; border-radius: 1mm; font-size: 6.8pt; white-space: nowrap; }
.hit { background: #e3f8ea; color: #0b6b3a; }
.miss { background: #eef1f4; color: #52667a; }
.pending { background: #fff4d6; color: #8a5a00; }
.observe { background: #e8f1ff; color: #124a9c; }
.two { display: flex; gap: 3mm; }
.two > section { flex: 1; min-width: 0; }
.box { border: 1px solid #d9e2ec; border-radius: 1.6mm; padding: 2.2mm 2.4mm; background: #fbfdff; }
.box p:last-child { margin-bottom: 0; }
ul { margin: 1mm 0 0 4mm; padding: 0; }
li { margin: 0 0 .8mm; }
.small { font-size: 7.4pt; color: #486581; }
.footer { margin-top: 3mm; border-top: 1px solid #d9e2ec; padding-top: 1.5mm; color: #627d98; font-size: 6.9pt; display: flex; justify-content: space-between; gap: 4mm; }
.id-stack { border: 1px solid #d9e2ec; border-radius: 1.4mm; padding: 1.2mm 1.8mm; background: #fbfdff; }
.sidline { display: flex; align-items: baseline; gap: 1mm; white-space: nowrap; font-size: 6.1pt; line-height: 1.45; border-bottom: 1px dotted #e4ebf2; }
.sidline:last-child { border-bottom: 0; }
.sidline .rank { color: #1f6feb; font-weight: 700; min-width: 5mm; }
.sidline .mono { font-size: 6.05pt; }
.name-grid { display: grid; grid-template-columns: 1fr 1fr; gap: .1mm 3mm; margin-top: 1mm; font-size: 6.2pt; line-height: 1.4; color: #243b53; }
.name-grid div { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rule-name { font-weight: 600; color: #0b2540; }
.rule-code { color: #1f6feb; font-weight: 700; margin-right: 1mm; }
.big-note { font-size: 8.2pt; color: #243b53; }
@media print { .no-print { display: none; } body { -webkit-print-color-adjust: exact; print-color-adjust: exact; } }
"""


def esc(value: Any) -> str:
    return html.escape(text(value), quote=True)


def fmt_int(value: Any) -> str:
    parsed = integer(value)
    return str(parsed) if parsed is not None else "—"


def fmt_ratio(hit: Any, known: Any) -> str:
    return f"{fmt_int(hit)} / {fmt_int(known)}"


def rule_badge(rule_state: str) -> str:
    css = {"命中": "hit", "未命中": "miss", "待补证": "pending"}.get(rule_state, "pending")
    return f'<span class="tag {css}">{esc(rule_state)}</span>'


def render_html(summary: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], output_path: Path) -> None:
    stats = summary["rules"]
    prior = summary["prior_union"]
    beyond = summary["beyond_prior"]
    n = summary["n"]
    digital = summary["digital"]
    legal = summary["legal_context"]
    quality = {item["product_id"]: item for item in summary["quality"]}

    def rule_row(key: str, threshold_text: str) -> str:
        item = stats[key]
        hit = item["hit_count"]
        known = item["both_known_count"]
        d = len(item["discovery_hits"])
        v = len(item["validation_hits"])
        sectors = len(item["sectors"])
        if item["family"] in ("new", "new_observed"):
            overlap = f'{len(item["overlap_prior"])} / 之外 {len(item["beyond_prior"])}'
        else:
            overlap = "—"
        return (
            "<tr>"
            f'<td class="center">{esc(item["code"])}</td>'
            f'<td><span class="rule-name">{esc(item["name"])}</span><br><span class="small">{esc(item["conditions"])}</span></td>'
            f'<td class="num">{hit} / {known}</td>'
            f'<td class="num">{d} / {v}</td>'
            f'<td class="num">{sectors}</td>'
            f'<td class="num">{overlap}</td>'
            f'<td class="center">{esc(threshold_text)}</td>'
            "</tr>"
        )

    previous_rows = "".join([
        rule_row("prior_branch_age", "对照"),
        rule_row("prior_patent_hiring", "对照"),
        rule_row("prior_hightech_patent", "对照"),
    ])
    new_rows = "".join([
        rule_row("new_invest_branch", "达到" if stats["new_invest_branch"]["threshold_met"] else "未达"),
        rule_row("new_invest_age", "达到" if stats["new_invest_age"]["threshold_met"] else "未达"),
        rule_row("new_promotion_domain", "达到" if stats["new_promotion_domain"]["threshold_met"] else "未达"),
    ])
    n4 = stats["new_site_patent"]
    n4_threshold = f"仅观察（{len(n4['sectors'])} 个门类）" if not n4["threshold_met"] else "达到"
    n4_row = rule_row("new_site_patent", n4_threshold)

    def beyond_line(item: Mapping[str, Any]) -> str:
        pending = "" if item["prior_known"] else ' <span class="tag pending">旧待补</span>'
        return (
            f'<div class="sidline"><span class="rank">{esc(item["row_number"])}</span>'
            f'<span class="mono">{esc(item["subject_id"])}</span>'
            f'<span class="tag observe">{esc("、".join(item["rules"]))}</span>{pending}</div>'
        )

    beyond_inline = "".join(beyond_line(item) for item in beyond["rows"]) or '<div class="sidline">没有旧并集之外的新规则命中。</div>'
    beyond_names = "".join(
        f'<div>{esc(item["row_number"])} {esc(item["enterprise_name"])}</div>'
        for item in beyond["rows"]
    )

    quality_notes = {
        INVEST: f"{fmt_int(quality[INVEST]['covered'])} 家接口总数正数；{fmt_int(quality[INVEST]['empty'])} 家空返回（未返回≠0）",
        PROMOTION: f"{fmt_int(quality[PROMOTION]['covered'])} 家有渠道/链接；{fmt_int(quality[PROMOTION]['empty'])} 家空返回",
        DOMAIN: f"{fmt_int(quality[DOMAIN]['covered'])} 家有域名；{fmt_int(digital['official_domain_subjects'])} 家官网标记；{fmt_int(quality[DOMAIN]['partial'])} 家部分页",
        SITE: f"{fmt_int(quality[SITE]['covered'])} 家有模块；{fmt_int(quality[SITE]['zero_subjects'])} 家四项功能明确为否",
        LEGAL: f"累计总数有披露 {fmt_int(legal['legal_event_subjects'])} 家（覆盖有记录 {fmt_int(quality[LEGAL]['covered'])} 家）；{fmt_int(quality[LEGAL]['empty'])} 家空返回列表；七类总数分列",
        ANOMALY: f"{fmt_int(legal['anomaly_event_subjects'])} 家接口累计；{fmt_int(legal['anomaly_record_subjects'])} 家有本期记录行",
        BRANCH: f"{fmt_int(quality[BRANCH]['covered'])} 家有记录（其中 {fmt_int(quality[BRANCH]['partial'])} 家带部分页标记）；{fmt_int(quality[BRANCH]['empty'])} 家空返回",
        HIRING: f"{fmt_int(quality[HIRING]['covered'])} 家有记录；{fmt_int(quality[HIRING]['partial'])} 家带部分页标记（含空返回）；仅取 2024–25",
        PATENT: f"{fmt_int(quality[PATENT]['covered'])} 家有累计类型；{fmt_int(quality[PATENT]['empty'])} 家空返回",
        TAG: f"{fmt_int(quality[TAG]['covered'])} 家覆盖；{fmt_int(quality[TAG]['zero_subjects'])} 家高新明确为 0",
    }
    quality_rows = "".join(
        "<tr>"
        f'<td>{esc(item["product"])}</td>'
        f'<td class="num">{fmt_int(item["covered"])}</td>'
        f'<td class="num">{fmt_int(item["empty"])}</td>'
        f'<td class="num">{fmt_int((item["not_queried"] or 0) + (item["error"] or 0))}</td>'
        f'<td class="num">{fmt_int(item["partial"])}</td>'
        f'<td class="num">{fmt_int(item["zero_subjects"])}</td>'
        f'<td>{esc(quality_notes.get(item["product_id"], ""))}</td>'
        "</tr>"
        for item in summary["quality"]
        if item["product_id"] in (INVEST, PROMOTION, DOMAIN, SITE, LEGAL, ANOMALY)
    )
    prior_quality = {item["product_id"]: item for item in summary["quality"]}
    prior_quality_line = (
        f'原三条口径：分支 {fmt_int(prior_quality[BRANCH]["covered"])} 家有记录/'
        f'{fmt_int(prior_quality[BRANCH]["partial"])} 家部分页；招聘 {fmt_int(prior_quality[HIRING]["covered"])} 家有记录/'
        f'{fmt_int(prior_quality[HIRING]["partial"])} 家部分页；专利 {fmt_int(prior_quality[PATENT]["covered"])} 家有累计类型；'
        f'企业标签 {fmt_int(prior_quality[TAG]["covered"])} 家覆盖、{fmt_int(prior_quality[TAG]["zero_subjects"])} 家高新明确为 0。'
    )

    prompts_rows = "".join(
        "<tr>"
        f'<td><span class="rule-code">{esc(stats[key]["code"])}</span><span class="rule-name">{esc(stats[key]["name"])}</span><br><span class="small">命中 {stats[key]["hit_count"]} 家；两项可判断 {stats[key]["both_known_count"]} 家</span></td>'
        f'<td>{esc(stats[key]["prompt"])}</td>'
        f'<td>{esc(stats[key]["boundary"])}</td>'
        "</tr>"
        for key in ("prior_branch_age", "prior_patent_hiring", "prior_hightech_patent",
                    "new_invest_branch", "new_invest_age", "new_promotion_domain", "new_site_patent")
    )

    digest = summary["input"]["digest"].replace("sha256:", "")[:16]
    display_title = text(summary.get("display_title")) or f"{n} 家优质客户：先看是谁、在哪，再看三类经营组合"
    html_doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(display_title)}</title>
<style>{CSS}</style></head>
<body>
<section class="page">
  <div class="kicker">客户经营事实速览 · 内部走访准备</div>
  <h1>{esc(display_title)}</h1>
  <p class="context">{esc(summary["scope"])}</p>
  <p class="meta">资料截至 {esc(summary["input"]["as_of"])} · 用户确认全部为优质客户 · 快照只代表取得日 · 不评分、不预测存款余额、不把司法事件当作正负价值条件</p>
  <div class="notice"><b>读法：</b>命中只表示两项来源事实同现；“未命中/待补证”不代表客户低价值。旧三条经营方式保留作对照；新增组合只看事实，不排序、不评分。待补证不是“否”，任一条件明确为否才判本组合未命中。</div>
  <div class="kpis">
    <div class="kpi"><b>{n}</b><span>已确权名单主体<br>按主体去重，未按集团归并</span></div>
    <div class="kpi"><b>{prior["count"]}</b><span>上一轮并集<br>原三条经营方式 {prior["operating_count"]} ∪ 原画像 {prior["segment_count"]}</span></div>
    <div class="kpi"><b>{summary["new_union"]["count"]}</b><span>新三条可报告组合<br>旧内 {summary["new_union"]["count"] - beyond["count"]} / 旧外 {beyond["count"]}</span></div>
    <div class="kpi"><b>{beyond["count"]}</b><span>旧并集之外新增<br>分半 {beyond["split"]["发现"]}/{beyond["split"]["复核"]}</span></div>
    <div class="kpi"><b>{summary["combined_union"]["count"]}</b><span>旧并集∪新三条<br>{summary["outside_combined"]} 家不在任何组合，仍是优质客户</span></div>
  </div>

  <h2>决策差异：三条可报告组合＋一条仅观察</h2>
  <table>
    <thead><tr><th style="width:6%">编号</th><th style="width:35%">组合与硬条件（仅事实）</th><th style="width:11%">命中/可判断</th><th style="width:10%">发现/复核</th><th style="width:7%">门类</th><th style="width:13%">与旧并集<br>重叠/之外</th><th style="width:10%">探索阈值</th></tr></thead>
    <tbody>{previous_rows}{new_rows}{n4_row}</tbody>
  </table>
  <p class="small">“可判断”=两个条件都已有明确是/否；“发现/复核”=SHA256 盐分半后的命中数。阈值：两半各≥5 家且≥2 个已知国标门类。新4 仅 {stats["new_site_patent"]["hit_count"]} 家、{len(stats["new_site_patent"]["sectors"])} 个门类，未进入可报告组合。原2 有 {stats["prior_patent_hiring"]["pending_count"]} 家招聘字段仍待补证，故可判断只有 {stats["prior_patent_hiring"]["both_known_count"]} 家。</p>

  <div class="two">
    <section>
      <h3>旧并集之外：{beyond["count"]} 家（精确 ID）</h3>
      <div class="id-stack">{beyond_inline}</div>
      <div class="name-grid">{beyond_names}</div>
      <p class="small">旧并集之外 {beyond["count"]} 家，其中 {beyond["confirmed_count"]} 家旧规则全部可判断；分半 {beyond["split"]["发现"]} 发现 / {beyond["split"]["复核"]} 复核。不是保证，只表示同批正样本两半重复。</p>
    </section>
    <section>
      <h3>数字/推广与法律/异常（分开看）</h3>
      <div class="box">
        <p><b>投资：</b>{fmt_int(digital["investment_total"].get("H"))} 家接口总数正数；累计 {fmt_int(digital["investment_total"].get("value"))} 家（按主体相加，未去重；来源累计快照）。<br>
        <b>域名：</b>{fmt_int(quality[DOMAIN]["covered"])} 家有域名记录，{fmt_int(digital["official_domain_subjects"])} 家官网标记；标记官网 {fmt_int(digital["official_domains"].get("value"))} 个、未标记 {fmt_int(digital["related_domains"].get("value"))} 个、已备案 {fmt_int(digital["filed_domains"].get("value"))} 个。<br>
        <b>推广：</b>{fmt_int(digital["promotion_subjects"])} 家有渠道/链接，链接 {fmt_int(digital["promotion_links"].get("value"))} 个；官网标记∩推广 = {fmt_int(digital["both_subjects"])} 家。<br>
        <b>官网功能：</b>{fmt_int(digital["website_function_subjects"])} 家有产品/方案/案例/招商任一；功能∩推广 = {fmt_int(digital["function_promotion_subjects"])} 家。</p>
      </div>
      <div class="box" style="margin-top:2mm">
        <p><b>法律：</b>{fmt_int(legal["legal_event_subjects"])} 家累计披露诉讼/执行记录；其中被执行人/失信/限高 {fmt_int(legal["enforcement_subjects"])} 家。七类总数分别列示，<b>不相加</b>；不推断当前仍在诉讼/执行，也不据此判低价值。<br>
        <b>经营异常：</b>接口累计 {fmt_int(legal["anomaly_event_subjects"])} 家，其中 {fmt_int(legal["anomaly_record_subjects"])} 家有本期记录行；企业标签异常 {fmt_int(legal["tag_anomaly_subjects"])} 家。法律与经营异常是两类不同事实；同现 {fmt_int(legal["legal_anomaly_overlap"])} 家，仍分列、不合并为评分。</p>
      </div>
      <p class="small">以上全部为描述性事实；没有负例、没有对照组、没有市场基准。所有比例只在本名单内成立。</p>
    </section>
  </div>

  <div class="footer"><span>内部走访准备 · 不是评级/评分/预测</span><span>输入摘要 {esc(digest)} · 第 1/2 页</span></div>
</section>

<section class="page">
  <h2>每类先问什么：银行 RM 可直接用</h2>
  <table>
    <thead><tr><th style="width:28%">组合（命中家数）</th><th style="width:39%">首次沟通先核实</th><th style="width:33%">不能由此推出</th></tr></thead>
    <tbody>{prompts_rows}</tbody>
  </table>
  <p class="small"><b>硬门槛与例外：</b>组合命中只要求两项事实均为“是”；任一条件“否”即本组合未命中，但客户仍可能命中其他组合。任一条件“待补证”时先补证，不淘汰客户；部分页只影响“未见”的负向判断，已见的正向标记不抹掉。</p>

  <h2>证据口径：0、无记录、未查询、部分页分开</h2>
  <table>
    <thead><tr><th style="width:20%">产品</th><th style="width:8%">有记录</th><th style="width:8%">空返回</th><th style="width:10%">未查询/错误</th><th style="width:8%">部分页</th><th style="width:8%">明确0/否</th><th style="width:38%">说明</th></tr></thead>
    <tbody>{quality_rows}</tbody>
  </table>
  <p class="small">“空返回”只表示没有取得记录，不等于数值 0；“明确0/否”只统计来源明确为零或四项功能均为否的主体。“部分页”是质量标记，可与“有记录/空返回”重叠，各列不要相加。招聘窗口固定为 2024-01-01–2025-12-31；专利类型不跨类相加；域名未标记不等于不属于该企业。{prior_quality_line}</p>

  <div class="two">
    <section>
      <h3>复现与门槛</h3>
      <div class="box">
        <p><b>分半盐：</b><span class="mono">{esc(summary["salt"])}</span><br>
        <b>方法：</b>{esc(summary["split"]["method"])}<br>
        <b>规模：</b>发现 {summary["split"]["discovery_count"]} / 复核 {summary["split"]["validation_count"]}。<br>
        <b>阈值：</b>两半各≥5 家且≥2 个已知国标门类；只表示同批正样本两半重复，不代表泛化、转化或余额。<br>
        <b>旧并集：</b>{prior["count"]} = 原三条经营方式 {prior["operating_count"]} ∪ 原三条行业规模画像 {prior["segment_count"]}（去重）。</p>
      </div>
    </section>
    <section>
      <h3>边界</h3>
      <div class="box">
        <p>名单是用户确认的全部优质客户，<b>没有负例/对照组</b>，不能计算好坏、转化率或市场份额。对外投资、招聘、推广、官网、诉讼、异常均为公开/已收录记录；快照不能还原任意历史时点。司法事件不参与任何组合的正负判断；经营异常含历史已移出记录，不等于当前仍在名录。所有金额/数量均不是客户存款、可归集资金或未来余额。字段边界详见工作簿「规则口径」。</p>
      </div>
    </section>
  </div>

  <div class="footer"><span>100% 本地静态 HTML；无网络/模型调用；不写回源报告</span><span>第 2/2 页 · 审计 JSON 与逐企工作簿同目录</span></div>
</section>
</body></html>
"""
    tmp = output_path.with_name(output_path.name + ".writing")
    tmp.write_text(html_doc, encoding="utf-8")
    tmp.replace(output_path)


def fact_cell(fact: Fact) -> str:
    detail = fact.detail.strip()
    return f"{fact.label}｜{detail}" if detail else fact.label


def descriptive_cell(fact: Fact, yes_label: str, no_label: str) -> str:
    if fact.value is True:
        label = yes_label
    elif fact.state == "no_zero":
        label = f"{no_label}（明确0）"
    elif fact.state == "no_records":
        label = f"{no_label}（无记录）"
    elif fact.state == "no_observed":
        label = f"{no_label}（明确未见）"
    else:
        label = fact.label
    detail = fact.detail.strip()
    return f"{label}｜{detail}" if detail else label


def rule_hits_text(row: Mapping[str, Any]) -> str:
    codes = []
    for key, rule in row["rules"].items():
        if rule.hit:
            codes.append(f"{rule.code} {rule.name}")
    return "；".join(codes) if codes else "—"


def first_prompt(row: Mapping[str, Any]) -> str:
    order = ("new_invest_branch", "new_invest_age", "new_promotion_domain", "new_site_patent",
             "prior_branch_age", "prior_patent_hiring", "prior_hightech_patent")
    for key in order:
        rule = row["rules"][key]
        if rule.hit:
            return rule.prompt
    pending = [rule for rule in row["rules"].values() if rule.state == "待补证"]
    if pending:
        rule = pending[0]
        return f"先补证「{rule.name}」：{rule.definition} 不因资料缺失淘汰客户。"
    return "本表组合均未命中；按普通经营访谈，不据此判低价值。"


def boundary_text(row: Mapping[str, Any]) -> str:
    for key in ("new_invest_branch", "new_invest_age", "new_promotion_domain", "new_site_patent",
                "prior_branch_age", "prior_patent_hiring", "prior_hightech_patent"):
        rule = row["rules"][key]
        if rule.hit:
            return rule.boundary
    return "命中=两项来源事实同现；未命中/待补证≠低价值；不预测存款、不用司法事件评分。"


def coverage_summary(index: EvidenceIndex, row: Mapping[str, Any]) -> str:
    parts = []
    for pid, short in ((INVEST, "投资"), (PROMOTION, "推广"), (DOMAIN, "域名"),
                       (SITE, "官网")):
        flags = coverage_flags(index.coverage_for(row["subject_id"], pid))
        if flags["state"] is None:
            parts.append(f"{short}:无覆盖")
        elif flags["partial"]:
            parts.append(f"{short}:部分")
        elif flags["state"] == "covered":
            parts.append(f"{short}:有记录")
        elif flags["state"] == "empty":
            parts.append(f"{short}:空返回")
        elif flags["state"] == "not_queried":
            parts.append(f"{short}:未查询")
        elif flags["state"] == "error":
            parts.append(f"{short}:错误")
        else:
            parts.append(f"{short}:{flags['label']}")
    for pid, short, fact_key in ((LEGAL, "法律", "legal"), (ANOMALY, "异常", "anomaly")):
        fact = row["facts"][fact_key]
        if fact.value is True:
            parts.append(f"{short}:有事件")
        elif fact.state == "no_zero":
            parts.append(f"{short}:明确0")
        elif fact.state == "no_records":
            parts.append(f"{short}:空返回")
        else:
            flags = coverage_flags(index.coverage_for(row["subject_id"], pid))
            parts.append(f"{short}:{flags['label']}")
    return "；".join(parts)


def seed_headers() -> list[tuple[str, str]]:
    return [
        ("row_number", "原序"),
        ("submitted", "原始名单名称"),
        ("name", "核实主体"),
        ("code", "统一社会信用代码"),
        ("city", "注册市"),
        ("industry", "国标门类"),
        ("size", "规模"),
        ("found", "成立日期"),
        ("age", "成立年数"),
        ("branch_fact", "在营分支事实"),
        ("branch_detail", "分支明细"),
        ("invest_fact", "对外投资事实"),
        ("invest_total", "对外投资总数（源）"),
        ("invest_records", "被投记录数"),
        ("invest_active", "在营被投数"),
        ("invest_names", "对外投资明细（已披露）"),
        ("patent_fact", "累计专利事实"),
        ("patent_types", "专利类型原值"),
        ("hiring_fact", "2024–25招聘事实"),
        ("hiring_jobs", "2024–25岗位数（下界）"),
        ("hightech_fact", "高新标记事实"),
        ("domain_fact", "官网标记事实"),
        ("domain_names", "官网域名"),
        ("site_fact", "官网功能事实"),
        ("site_functions", "官网功能（案例/产品/方案/招商）"),
        ("promo_fact", "推广事实"),
        ("promo_sources", "推广渠道"),
        ("promo_links", "推广链接数"),
        ("promo_last", "最后推广时间"),
        ("anomaly_fact", "经营异常事实"),
        ("anomaly_count", "异常总数（源）"),
        ("anomaly_records", "异常记录数"),
        ("anomaly_removed", "异常有移出日期数"),
        ("legal_fact", "法律事件事实（仅描述）"),
        ("legal_totals", "法律各类总数（分列，不合计）"),
        ("legal_enforcement", "执行/失信/限高（分列）"),
        ("prior_1", "旧1 成熟分支"),
        ("prior_2", "旧2 专利＋招聘"),
        ("prior_3", "旧3 高新＋专利"),
        ("seg_1", "旧画像1 中型批发零售"),
        ("seg_2", "旧画像2 中型商务服务"),
        ("seg_3", "旧画像3 大型科研技术服务"),
        ("prior_union", "旧并集"),
        ("new_1", "新1 投资＋在营分支"),
        ("new_2", "新2 投资＋成立≥10年"),
        ("new_3", "新3 推广＋明确官网标记"),
        ("new_4", "新4 官网功能＋专利（仅观察）"),
        ("new_union", "新三条并集"),
        ("beyond", "旧并集之外"),
        ("coverage", "六项新产品覆盖摘要"),
        ("split", "分半"),
        ("split_rank", "分半序"),
        ("prompt", "首次沟通问题"),
        ("boundary", "不能由此推出"),
        ("subject_id", "主体ID"),
        ("source_row", "原始行号"),
        ("all_rules", "规则命中（旧/新，用于匹配）"),
    ]


def seed_values(row: Mapping[str, Any], index: EvidenceIndex) -> list[Any]:
    facts = row["facts"]
    branch = facts["branch"]
    invest = facts["investment"]
    patent = facts["patent"]
    hiring = facts["hiring"]
    hightech = facts["hightech"]
    domain = facts["domain"]
    site = facts["website_function"]
    promo = facts["promotion"]
    anomaly = facts["anomaly"]
    legal = facts["legal"]
    legal_totals = []
    for _field, label, short in M_LEGAL_TOTALS:
        value = legal.data.get("totals", {}).get(label)
        legal_totals.append(f"{short}={'未返回' if value is None else int(value)}")
    enforcement = []
    for field_name, label, short in M_LEGAL_TOTALS:
        if field_name in ("enforcementTotal", "edTotal", "limitedTotal"):
            value = legal.data.get("totals", {}).get(label)
            enforcement.append(f"{short}={'未返回' if value is None else int(value)}")
    prior_union = "命中" if row["prior_hit"] else ("待补证" if not row["prior_known"] else "未命中")
    beyond = "是" if row["new_only"] else ("否" if row["new_hit"] and row["prior_hit"] else "—")
    new_union_state = "命中" if row["new_hit"] else (
        "待补证" if any(row["rules"][key].state == "待补证" for key in ("new_invest_branch", "new_invest_age", "new_promotion_domain"))
        else "未命中"
    )
    return [
        row["row_number"],
        row["submitted"],
        row["name"],
        row["code"],
        row["city"],
        row["industry_l1"],
        row["size"],
        row["found_time"],
        facts["age"].data.get("years"),
        fact_cell(branch),
        branch.detail,
        fact_cell(invest),
        invest.data.get("total"),
        invest.data.get("records"),
        invest.data.get("active"),
        "、".join(invest.data.get("names", [])[:12]) + ("…" if len(invest.data.get("names", [])) > 12 else ""),
        fact_cell(patent),
        "；".join(f"{PATENT_FIELDS.get(k, k)}={int(v) if float(v).is_integer() else v}" for k, v in patent.data.get("counts", {}).items()),
        fact_cell(hiring),
        hiring.data.get("jobs"),
        fact_cell(hightech),
        fact_cell(domain),
        "、".join((item.get("name") or item.get("url")) for item in domain.data.get("official_domains", [])[:8]),
        fact_cell(site),
        "、".join(site.data.get("true_functions", [])),
        fact_cell(promo),
        "、".join(promo.data.get("sources", [])[:8]),
        promo.data.get("links"),
        promo.data.get("last"),
        descriptive_cell(anomaly, "有异常记录", "无异常记录"),
        anomaly.data.get("count"),
        anomaly.data.get("records"),
        anomaly.data.get("removed"),
        descriptive_cell(legal, "有事件记录", "无事件记录"),
        "；".join(legal_totals),
        "；".join(enforcement),
        row["rules"]["prior_branch_age"].state,
        row["rules"]["prior_patent_hiring"].state,
        row["rules"]["prior_hightech_patent"].state,
        row["rules"]["segment_mid_wholesale"].state,
        row["rules"]["segment_mid_business"].state,
        row["rules"]["segment_large_research"].state,
        prior_union,
        row["rules"]["new_invest_branch"].state,
        row["rules"]["new_invest_age"].state,
        row["rules"]["new_promotion_domain"].state,
        row["rules"]["new_site_patent"].state,
        new_union_state,
        beyond,
        coverage_summary(index, row),
        row["split"],
        row["split_rank"],
        first_prompt(row),
        boundary_text(row),
        row["subject_id"],
        row["row_number"],
        rule_hits_text(row),
    ]


def write_xlsx(summary: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], index: EvidenceIndex, output_path: Path) -> None:
    if xlsxwriter is None:
        raise SystemExit("缺少 XlsxWriter；请先安装 requirements.txt 中的依赖。")
    workbook = xlsxwriter.Workbook(str(output_path), {"nan_inf_to_errors": True})
    workbook.set_properties({
        "title": text(summary.get("display_title")) or "客户经营事实速览与下一批筛选",
        "subject": summary["scope"],
        "author": "customer-cohort-profile-skill",
        "comments": "离线生成；不预测存款余额；司法事件不参与规则。",
    })
    fmt = {
        "title": workbook.add_format({"bold": True, "font_size": 16, "font_color": "#0B2540"}),
        "subtitle": workbook.add_format({"font_size": 9, "font_color": "#52667A", "text_wrap": True, "valign": "top"}),
        "section": workbook.add_format({"bold": True, "font_size": 11, "font_color": "#0B2540", "top": 1, "top_color": "#1F6FEB"}),
        "header": workbook.add_format({"bold": True, "font_color": "#FFFFFF", "bg_color": "#0F2D4A", "border": 1,
                                       "border_color": "#0F2D4A", "text_wrap": True, "valign": "vcenter", "align": "center"}),
        "cell": workbook.add_format({"font_size": 9, "text_wrap": True, "valign": "top", "border": 1, "border_color": "#D9E2EC"}),
        "cell_num": workbook.add_format({"font_size": 9, "num_format": "0", "align": "right", "valign": "top", "border": 1, "border_color": "#D9E2EC"}),
        "cell_date": workbook.add_format({"font_size": 9, "num_format": "yyyy-mm-dd", "valign": "top", "border": 1, "border_color": "#D9E2EC"}),
        "input": workbook.add_format({"font_size": 9, "bg_color": "#FFF2CC", "border": 1, "border_color": "#D6B656", "valign": "top"}),
        "formula": workbook.add_format({"font_size": 9, "bg_color": "#EAF2FB", "border": 1, "border_color": "#D9E2EC", "valign": "top"}),
        "hit": workbook.add_format({"bg_color": "#E3F8EA", "font_color": "#0B6B3A", "bold": True}),
        "miss": workbook.add_format({"bg_color": "#EEF1F4", "font_color": "#52667A"}),
        "pending": workbook.add_format({"bg_color": "#FFF4D6", "font_color": "#8A5A00"}),
        "observe": workbook.add_format({"bg_color": "#E8F1FF", "font_color": "#124A9C"}),
        "small": workbook.add_format({"font_size": 8, "font_color": "#52667A", "text_wrap": True, "valign": "top"}),
        "bold": workbook.add_format({"bold": True, "font_size": 9, "text_wrap": True, "valign": "top"}),
        "note": workbook.add_format({"font_size": 8, "font_color": "#7A4B00", "bg_color": "#FFF8ED", "text_wrap": True, "valign": "top", "border": 1, "border_color": "#F0D6A8"}),
    }

    # ---- 使用说明 -------------------------------------------------------
    ws = workbook.add_worksheet("使用说明")
    ws.hide_gridlines(2)
    ws.set_column("A:A", 3)
    ws.set_column("B:B", 22)
    ws.set_column("C:H", 26)
    ws.merge_range("B2:H2", "客户经营事实速览与下一批筛选", fmt["title"])
    ws.merge_range("B3:H3", summary["scope"], fmt["subtitle"])
    ws.write("B5", "这份工作簿是什么", fmt["bold"])
    ws.merge_range("C5:H5", "对用户确认的全部优质客户做事实性复盘：保留上一轮三条经营方式与三条行业规模画像，新增三条可报告组合（新1–新3）及一条仅观察组合（新4）。不评分、不排序、不预测存款余额，不把司法事件当作正负价值条件。", fmt["cell"])
    ws.write("B6", "先看哪张表", fmt["bold"])
    ws.merge_range("C6:H6", "「种子企业」逐企事实与规则；「新增名单」旧并集之外的精确 ID；「证据覆盖」查询状态；「规则口径」阈值与字段边界；「下一批筛选」粘贴下一批名单并用公式判定。", fmt["cell"])
    ws.write("B7", "三条可报告组合", fmt["bold"])
    ws.merge_range("C7:H7", f"新1 对外投资＋在营分支：{summary['rules']['new_invest_branch']['hit_count']} 家；新2 对外投资＋成立≥10年：{summary['rules']['new_invest_age']['hit_count']} 家；新3 推广＋明确官网标记：{summary['rules']['new_promotion_domain']['hit_count']} 家。三条并集 {summary['new_union']['count']} 家，旧并集之外 {summary['beyond_prior']['count']} 家（分半 {summary['beyond_prior']['split']['发现']}/{summary['beyond_prior']['split']['复核']}）。", fmt["cell"])
    ws.write("B8", "旧并集复算", fmt["bold"])
    ws.merge_range("C8:H8", f"上一轮并集 {summary['prior_union']['count']} 家 = 原三条经营方式 {summary['prior_union']['operating_count']} ∪ 原三条行业规模画像 {summary['prior_union']['segment_count']}（去重）；与新三条合并后 {summary['combined_union']['count']} 家，另有 {summary['outside_combined']} 家不在任何组合，仍是优质客户。", fmt["cell"])
    ws.write("B9", "读法（三态）", fmt["bold"])
    ws.merge_range("C9:H9", "是＝两项事实均有肯定证据；否＝至少一项明确为 0/无记录/明确未见；待补证＝未查询、错误、空返回、字段未返回或部分页。待补证不是“否”，不淘汰客户；未命中也不代表低价值。", fmt["cell"])
    ws.write("B10", "法律与异常", fmt["bold"])
    ws.merge_range("C10:H10", "法律诉讼七类累计总数分别列示、不相加；记录数只是窗口内已取得列表的下界。经营异常数量含历史上已移出记录；未返回移出日期不推为仍在名录。二者都不参与规则、不排序。", fmt["note"])
    ws.write("B11", "复现", fmt["bold"])
    ws.merge_range("C11:H11", f"资料时点 {summary['input']['as_of']}；盐 {summary['salt']}；SHA256 升序前 {summary['split']['discovery_count']} 发现 / 后 {summary['split']['validation_count']} 复核。审计 JSON 逐规则列出 subject_id 与分半。", fmt["cell"])
    ws.write("B12", "运行方式", fmt["bold"])
    ws.merge_range("C12:H12", "python scripts/seed_operating_brief.py --input <合并report.json> --output-dir <目录> --positive-seeds [--salt …] [--audit-json …]。没有 --positive-seeds 不生成文件；全程无网络/模型调用。", fmt["cell"])
    ws.write("B13", "输出", fmt["bold"])
    ws.merge_range("C13:H13", "operating_brief.html（A4 两页，可浏览器打印 PDF）；operating_brief.xlsx（本工作簿）；operating_brief_audit.json（可核验的结构化审计）。", fmt["cell"])
    ws.set_row(4, 30)
    for row_index in range(5, 13):
        ws.set_row(row_index, 46)

    # ---- 种子企业 -------------------------------------------------------
    headers = seed_headers()
    ws = workbook.add_worksheet("种子企业")
    ws.hide_gridlines(2)
    ws.merge_range(0, 0, 0, len(headers) - 1, f"{summary['n']} 个已确权名单主体｜逐企事实、旧/新组合与覆盖", fmt["title"])
    ws.merge_range(1, 0, 1, len(headers) - 1, summary["scope"], fmt["subtitle"])
    ws.merge_range(2, 0, 2, len(headers) - 1, "不是排名。按原名单顺序；命中只表示两项事实同现。是/否/待补证三态分开；空返回不等于 0。法律事件仅描述，不参与规则。", fmt["note"])
    header_row = 4
    for col_index, (key, label) in enumerate(headers):
        ws.write(header_row, col_index, label, fmt["header"])
        if key in ("branch_fact", "invest_fact", "patent_fact", "hiring_fact", "domain_fact", "site_fact", "promo_fact", "anomaly_fact", "legal_fact"):
            ws.write_comment(header_row, col_index, "完整形态：明确是/否/待补证｜事实摘要。待补证不是否。", {"x_scale": 2.2, "y_scale": 1.4})
        if key in ("prior_union", "new_union", "beyond"):
            ws.write_comment(header_row, col_index, "旧并集=原三条经营方式∪原三条行业规模画像；新三条=新1–新3；新4仅观察，不计入。", {"x_scale": 2.5, "y_scale": 1.5})
    widths = {
        "row_number": 5, "submitted": 26, "name": 28, "code": 20, "city": 10, "industry": 18,
        "size": 10, "found": 11, "age": 7, "branch_fact": 18, "branch_detail": 32,
        "invest_fact": 20, "invest_total": 9, "invest_records": 8, "invest_active": 8, "invest_names": 36,
        "patent_fact": 18, "patent_types": 30, "hiring_fact": 20, "hiring_jobs": 8,
        "hightech_fact": 15, "domain_fact": 22, "domain_names": 28, "site_fact": 22,
        "site_functions": 20, "promo_fact": 20, "promo_sources": 24, "promo_links": 8,
        "promo_last": 11, "anomaly_fact": 22, "anomaly_count": 8, "anomaly_records": 8,
        "anomaly_removed": 8, "legal_fact": 26, "legal_totals": 40, "legal_enforcement": 26,
        "prior_1": 15, "prior_2": 15, "prior_3": 15, "seg_1": 16, "seg_2": 16, "seg_3": 20,
        "prior_union": 12, "new_1": 16, "new_2": 18, "new_3": 18, "new_4": 18,
        "new_union": 12, "beyond": 12, "coverage": 40, "split": 7, "split_rank": 7,
        "prompt": 42, "boundary": 42, "subject_id": 44, "source_row": 8, "all_rules": 40,
    }
    for col_index, (key, _label) in enumerate(headers):
        ws.set_column(col_index, col_index, widths.get(key, 12))
    last_row = header_row + len(rows)
    for offset, row in enumerate(rows):
        excel_row = header_row + 1 + offset
        values = seed_values(row, index)
        for col_index, ((key, _label), value) in enumerate(zip(headers, values)):
            cell_format = fmt["cell"]
            if key in ("row_number", "age", "invest_total", "invest_records", "invest_active",
                       "hiring_jobs", "promo_links", "anomaly_count", "anomaly_records",
                       "anomaly_removed", "split_rank", "source_row"):
                cell_format = fmt["cell_num"]
            elif key == "found":
                cell_format = fmt["cell_date"]
            elif key in ("prior_1", "prior_2", "prior_3", "seg_1", "seg_2", "seg_3",
                         "prior_union", "new_1", "new_2", "new_3", "new_4", "new_union", "beyond"):
                if value == "命中":
                    cell_format = fmt["hit"]
                elif value == "未命中":
                    cell_format = fmt["miss"]
                elif value == "待补证":
                    cell_format = fmt["pending"]
                elif value == "是":
                    cell_format = fmt["hit"]
            if key == "found":
                parsed, gran = parse_date_value(value)
                if parsed and gran == "day":
                    ws.write_datetime(excel_row, col_index, datetime.combine(parsed, datetime.min.time()), cell_format)
                else:
                    ws.write_string(excel_row, col_index, text(value), cell_format)
            elif isinstance(value, bool):
                ws.write_string(excel_row, col_index, "是" if value else "否", cell_format)
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                ws.write_number(excel_row, col_index, float(value), cell_format)
            elif value is None:
                ws.write_blank(excel_row, col_index, None, cell_format)
            else:
                ws.write_string(excel_row, col_index, text(value), cell_format)
        ws.set_row(excel_row, 42)
    ws.autofilter(header_row, 0, max(header_row, last_row), len(headers) - 1)
    ws.freeze_panes(header_row + 1, 3)
    ws.set_landscape()
    ws.set_paper(9)
    ws.fit_to_pages(1, 0)
    ws.set_margins(0.3, 0.3, 0.4, 0.4)
    ws.set_header("&L" + f"{summary['n']} 个已确权名单主体" + "&R资料截至 " + summary["input"]["as_of"])
    ws.set_footer("&L内部走访准备；不是评级/预测&R第 &P/&N 页")
    ws.set_tab_color("#1F6FEB")

    # ---- 证据覆盖 -------------------------------------------------------
    ws = workbook.add_worksheet("证据覆盖")
    ws.hide_gridlines(2)
    cov_headers = ["原序", "核实主体", "主体ID", "产品ID", "产品", "主题", "覆盖状态", "状态说明",
                   "记录数", "分母可用", "原因/质量标记", "证据条数", "部分页", "未查询/错误"]
    ws.merge_range(0, 0, 0, len(cov_headers) - 1, "逐企×产品覆盖状态｜零、无记录、未查询、错误、部分页分开", fmt["title"])
    ws.merge_range(1, 0, 1, len(cov_headers) - 1, "产品级 H 只表示“有观测记录”，不等于官网标记、诉讼不利结论或信用风险；字段级数字见「规则口径」。", fmt["note"])
    for col_index, label in enumerate(cov_headers):
        ws.write(3, col_index, label, fmt["header"])
    cov_widths = [5, 28, 44, 24, 20, 12, 14, 22, 8, 8, 30, 8, 7, 9]
    for col_index, width in enumerate(cov_widths):
        ws.set_column(col_index, col_index, width)
    cov_row = 4
    for row in rows:
        for pid, _name, _topic in PRODUCTS:
            cov = index.coverage_for(row["subject_id"], pid)
            flags = coverage_flags(cov)
            values = [
                row["row_number"], row["name"], row["subject_id"], pid, PRODUCT_NAME.get(pid, pid),
                PRODUCT_TOPIC.get(pid, ""), flags["state"] or "无覆盖记录", flags["label"],
                flags["record_count"], "是" if (cov or {}).get("denominator_eligible") else "否",
                flags["reason"], index.evidence_count(row["subject_id"], pid),
                "是" if flags["partial"] else "否",
                "是" if flags["state"] in ("not_queried", "error", "not_applicable") else "否",
            ]
            for col_index, value in enumerate(values):
                cell_format = fmt["cell_num"] if col_index in (0, 8, 11) else fmt["cell"]
                if col_index == 6 and value == "covered":
                    cell_format = fmt["hit"]
                elif col_index == 6 and value == "empty":
                    cell_format = fmt["miss"]
                elif col_index == 6 and value == "not_queried":
                    cell_format = fmt["pending"]
                elif col_index == 6 and value == "error":
                    cell_format = fmt["pending"]
                if value is None:
                    ws.write_blank(cov_row, col_index, None, cell_format)
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    ws.write_number(cov_row, col_index, float(value), cell_format)
                else:
                    ws.write_string(cov_row, col_index, text(value), cell_format)
            cov_row += 1
    ws.autofilter(3, 0, max(3, cov_row - 1), len(cov_headers) - 1)
    ws.freeze_panes(4, 3)
    ws.set_landscape()
    ws.set_paper(9)
    ws.fit_to_pages(1, 0)
    ws.set_header("&L逐企×产品覆盖&R资料截至 " + summary["input"]["as_of"])
    ws.set_footer("&L空返回≠0；部分页只影响未见负向&R第 &P/&N 页")
    ws.set_tab_color("#8A5A00")

    # ---- 规则口径 -------------------------------------------------------
    ws = workbook.add_worksheet("规则口径")
    ws.hide_gridlines(2)
    ws.set_column("A:A", 16)
    ws.set_column("B:B", 16)
    ws.set_column("C:C", 32)
    ws.set_column("D:F", 24)
    ws.set_column("G:J", 10)
    ws.set_column("K:N", 12)
    ws.set_column("O:P", 48)
    ws.merge_range("A1:P1", "规则口径、阈值、覆盖与字段边界", fmt["title"])
    ws.merge_range("A3:P3", summary["scope"], fmt["subtitle"])
    labels = [
        ("资料时点", summary["input"]["as_of"], fmt["cell_date"]),
        ("适用范围", f"{summary['n']} 个已确权名单主体；{SCOPE_NOTE}；用户确认全部为优质客户，无负例。", fmt["cell"]),
        ("旧并集复算", summary["prior_union"]["count"], fmt["cell_num"]),
        ("成立≥10年门槛（成立日期≤）", minus_years(datetime.fromisoformat(summary["input"]["as_of"]).date(), 10), fmt["cell_date"]),
        ("招聘窗口起", PRIOR_WINDOW[0], fmt["cell_date"]),
        ("招聘窗口止", PRIOR_WINDOW[1], fmt["cell_date"]),
        ("分半盐", summary["salt"], fmt["cell"]),
        ("分半方法", summary["split"]["method"], fmt["cell"]),
        ("输入报告摘要", summary["input"]["digest"], fmt["cell"]),
        ("新三条并集", summary["new_union"]["count"], fmt["cell_num"]),
        ("旧并集之外（观察）", summary["beyond_prior"]["count"], fmt["cell_num"]),
    ]
    for offset, (label, value, value_format) in enumerate(labels):
        row_index = 3 + offset
        ws.write(row_index, 0, label, fmt["bold"])
        if isinstance(value, date):
            ws.write_datetime(row_index, 1, datetime.combine(value, datetime.min.time()), value_format)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            ws.write_number(row_index, 1, float(value), value_format)
        else:
            ws.merge_range(row_index, 1, row_index, 15, text(value), value_format)
        ws.set_row(row_index, 30)
    ws.merge_range("A15:P15", "七类组合：上一轮三条经营方式＋三条行业规模画像（复算旧并集）＋新三条可报告＋新4仅观察", fmt["section"])
    rule_headers = ["编号", "类别", "组合", "硬条件（仅事实）", "判定口径", "命中", "两项可判断", "待补证",
                    "发现半命中", "复核半命中", "门类数", "探索阈值", "与旧并集重叠", "旧并集之外",
                    "首次沟通先核实", "不能由此推出"]
    for col_index, label in enumerate(rule_headers):
        ws.write(16, col_index, label, fmt["header"])
    rule_keys = ["prior_branch_age", "prior_patent_hiring", "prior_hightech_patent",
                 "segment_mid_wholesale", "segment_mid_business", "segment_large_research",
                 "new_invest_branch", "new_invest_age", "new_promotion_domain", "new_site_patent"]
    for offset, key in enumerate(rule_keys):
        item = summary["rules"][key]
        row_index = 17 + offset
        if item["threshold_met"]:
            threshold = "达到"
        elif item["family"] in ("new", "new_observed"):
            threshold = "未达" if key != "new_site_patent" else "仅观察"
        else:
            threshold = "—"
        overlap = "—" if item["family"] not in ("new", "new_observed") else len(item["overlap_prior"])
        beyond = "—" if item["family"] not in ("new", "new_observed") else len(item["beyond_prior"])
        values = [
            item["code"], item["family"], item["name"], item["conditions"], item["definition"],
            item["hit_count"], item["both_known_count"], item["pending_count"],
            len(item["discovery_hits"]), len(item["validation_hits"]), len(item["sectors"]),
            threshold, overlap, beyond, item["prompt"], item["boundary"],
        ]
        for col_index, value in enumerate(values):
            cell_format = fmt["cell_num"] if col_index in (5, 6, 7, 8, 9, 10, 12, 13) else fmt["cell"]
            ws.write(row_index, col_index, value, cell_format)
        ws.set_row(row_index, 58)
    ws.merge_range("A28:P28", "字段级覆盖：产品级 H 只表示有观测记录；以下数字保持字段口径，不混为官网/诉讼/异常结论", fmt["section"])
    quality_headers = ["产品", "主题", "有记录", "空返回", "未查询", "错误", "部分页", "明确0/否", "证据条数", "字段级说明"]
    for col_index, label in enumerate(quality_headers):
        ws.write(29, col_index, label, fmt["header"])
    quality_notes = {
        INVEST: "对外投资总数/被投企业为累计快照；总数≠本期间新增，被投成立日≠投资发生日。",
        PROMOTION: "渠道/链接/最后时间分别列示；链接数不是曝光、点击、费用或成交。",
        DOMAIN: "标记官网/未标记/已备案三个域名数分开；未标记不等于不属于该企业。",
        SITE: "四项业务功能（产品/方案/案例/招商）与HTTPS/App/英文/登录分开。",
        LEGAL: "七类累计总数分别列示、不相加；记录数只是窗口内已取得列表下界。",
        ANOMALY: "anomalyCount含历史已移出；未返回移出日期不推为仍在名录。",
        BRANCH: "分支状态明确在营/存续才算；空返回≠没有分支。",
        HIRING: "窗口2024-01-01–2025-12-31；部分页只影响未见负向。",
        PATENT: "四类专利分别列示，不跨类相加；累计快照无业务年份。",
        TAG: "isHighTechEnterprise明确=1才算；空不是0。",
    }
    quality_by_pid = {item["product_id"]: item for item in summary["quality"]}
    for offset, (pid, _name, _topic) in enumerate([
        (INVEST, "", ""), (PROMOTION, "", ""), (DOMAIN, "", ""), (SITE, "", ""),
        (LEGAL, "", ""), (ANOMALY, "", ""), (BRANCH, "", ""), (HIRING, "", ""),
        (PATENT, "", ""), (TAG, "", ""),
    ]):
        item = quality_by_pid[pid]
        row_index = 30 + offset
        values = [item["product"], item["topic"], item["covered"], item["empty"], item["not_queried"],
                  item["error"], item["partial"], item["zero_subjects"], item["evidence_rows"], quality_notes[pid]]
        for col_index, value in enumerate(values):
            cell_format = fmt["cell_num"] if 2 <= col_index <= 8 else fmt["cell"]
            ws.write(row_index, col_index, value, cell_format)
        ws.set_row(row_index, 42)
    ws.merge_range("A41:P41", "「部分页」是质量标记，可与「有记录/空返回」重叠；各列不要相加。产品级 H 只表示有观测记录。", fmt["small"])
    ws.merge_range("A42:P42", "字段边界", fmt["section"])
    boundaries = [
        "官网：只有 resultList.isHomePage 明确为 1/是/官网才计“官网标记”；域名存在、备案号、官网功能模块都不能替代 isHomePage。",
        "推广：prmtSources 非空或 prmtLinksNumber>0 才算正；lastPrmtTime 只说明最后一次可观察推广时间，不代表持续投放。",
        "法律：caTotal/caLianTotal/caKaitingTotal/jdTotal/enforcementTotal/edTotal/limitedTotal 七类分别列示，绝不相加；列表≤50条，记录数是窗口内下界；不推断当前状态或风险高低。",
        "经营异常：anomalyCount 为接口累计，含已移出；anomalyList 的 removeDate 仅在本期记录中可见，未返回不推为仍在名录。",
        "对外投资：total 为累计快照；resultList.foundTime 是被投企业成立日，不是投资发生日；持股比例来源值不换算、不相加。",
        "招聘：仅使用 recruitingPublishedTime 在 2024-01-01–2025-12-31 的记录；岗位数按企业/岗位/城市/日期去重，是下界，不是雇员数。",
        "专利：inventionApp/inventionLic/utilityModel/appearanceDesign 四类分别列示，不跨类相加；专利申请与授权不混。",
        "三态：是=明确肯定；否=明确0/无记录/明确未见；待补证=未查询、错误、空返回、字段未返回或部分页。空返回≠0；待补证≠否。",
    ]
    for offset, line in enumerate(boundaries):
        row_index = 43 + offset
        ws.merge_range(row_index, 0, row_index, 15, line, fmt["cell"])
        ws.set_row(row_index, 42)
    ws.merge_range("A52:P52", "复现", fmt["section"])
    ws.merge_range("A53:P53", f"盐 {summary['salt']}；SHA256('<salt>|<subject_id>') 升序，前 {summary['split']['discovery_count']} 发现 / 后 {summary['split']['validation_count']} 复核。旧并集 {summary['prior_union']['count']} = 原三条经营方式 {summary['prior_union']['operating_count']} ∪ 原三条行业规模画像 {summary['prior_union']['segment_count']}。新三条并集 {summary['new_union']['count']}；旧并集之外 {summary['beyond_prior']['count']}，分半 {summary['beyond_prior']['split']['发现']}/{summary['beyond_prior']['split']['复核']}。", fmt["cell"])
    ws.set_row(52, 50)
    ws.set_landscape()
    ws.set_paper(9)
    ws.fit_to_pages(1, 0)
    ws.set_tab_color("#0F2D4A")

    # ---- 新增名单 -------------------------------------------------------
    ws = workbook.add_worksheet("新增名单")
    ws.hide_gridlines(2)
    add_headers = ["原序", "核实主体", "主体ID", "国标门类", "规模", "新规则命中", "新规则键",
                   "旧并集", "旧规则可判断", "旧并集之外", "触发事实", "首次沟通", "边界"]
    ws.merge_range(0, 0, 0, len(add_headers) - 1, "旧并集之外的精确 ID｜仅新1–新4观察，不是排名", fmt["title"])
    ws.merge_range(1, 0, 1, len(add_headers) - 1, f"旧并集 {summary['prior_union']['count']} 家；新三条并集 {summary['new_union']['count']} 家；旧并集之外 {summary['beyond_prior']['count']} 家（其中 {summary['beyond_prior']['confirmed_count']} 家旧规则全部可判断）。新4仅观察，不计入三条并集。", fmt["note"])
    for col_index, label in enumerate(add_headers):
        ws.write(3, col_index, label, fmt["header"])
    for col_index, width in enumerate([5, 30, 44, 20, 12, 20, 32, 12, 12, 16, 46, 42, 42]):
        ws.set_column(col_index, col_index, width)
    add_row = 4
    for row in rows:
        if not row["new_any4"]:
            continue
        hit_keys = [key for key in ("new_invest_branch", "new_invest_age", "new_promotion_domain", "new_site_patent")
                    if row["rules"][key].hit]
        hit_text = "；".join(f"{row['rules'][key].code} {row['rules'][key].name}" for key in hit_keys)
        trigger = "；".join(f"{row['rules'][key].name}：{row['rules'][key].condition_summary}" for key in hit_keys)
        if row["new_only"]:
            beyond_label = "是（确认）" if row["prior_known"] else "是（旧规则待补证）"
        else:
            beyond_label = "否（仍在旧并集）"
        values = [
            row["row_number"], row["name"], row["subject_id"], row["industry_l1"], row["size"],
            hit_text, "、".join(hit_keys), "命中" if row["prior_hit"] else ("待补证" if not row["prior_known"] else "未命中"),
            "是" if row["prior_known"] else "否", beyond_label, trigger, first_prompt(row), boundary_text(row),
        ]
        for col_index, value in enumerate(values):
            cell_format = fmt["cell_num"] if col_index == 0 else fmt["cell"]
            if col_index in (5, 6) and row["new_only"]:
                cell_format = fmt["hit"]
            ws.write(add_row, col_index, value, cell_format)
        ws.set_row(add_row, 42)
        add_row += 1
    ws.autofilter(3, 0, max(3, add_row - 1), len(add_headers) - 1)
    ws.freeze_panes(4, 3)
    ws.set_landscape()
    ws.set_paper(9)
    ws.fit_to_pages(1, 0)
    ws.set_tab_color("#0B6B3A")

    # ---- 下一批筛选 -----------------------------------------------------
    ws = workbook.add_worksheet("下一批筛选")
    ws.hide_gridlines(2)
    screen_headers = [
        ("name", "企业全称（必填）", 26),
        ("industry", "国标行业门类（填写）", 20),
        ("size", "标准规模（填写）", 14),
        ("found", "成立日期（填写）", 13),
        ("branch", "有在营分支", 11),
        ("invest", "有对外投资", 11),
        ("invest_active", "被投企业有在营", 12),
        ("domain", "官网标记（isHomePage=是）", 14),
        ("site_function", "官网功能（案例/产品/方案/招商任一）", 20),
        ("promotion", "推广渠道/链接", 12),
        ("hiring", "2024–25有招聘", 12),
        ("patent", "累计专利>0", 11),
        ("hightech", "高新标记", 11),
        ("seg_1", "旧画像 中型批发零售", 14),
        ("seg_2", "旧画像 中型商务服务", 14),
        ("seg_3", "旧画像 大型科研技术服务", 18),
        ("prior_1", "原1 成熟分支", 14),
        ("prior_2", "原2 专利＋招聘", 14),
        ("prior_3", "原3 高新＋专利", 14),
        ("new_1", "新1 投资＋在营分支", 16),
        ("new_2", "新2 投资＋成立≥10年", 18),
        ("new_3", "新3 推广＋官网标记", 16),
        ("new_4", "新4 官网功能＋专利", 16),
        ("prior_union", "旧并集", 12),
        ("new_any", "新规则命中（去重）", 14),
        ("beyond", "旧并集之外", 12),
        ("prompt", "第一项应核实什么", 46),
        ("seed", "是否原种子客户", 14),
        ("seed_rule", "匹配到的种子规则", 24),
        ("boundary", "判定边界", 40),
    ]
    col = {key: xlsxwriter.utility.xl_col_to_name(index) for index, (key, _label, _width) in enumerate(screen_headers)}
    ws.merge_range(0, 0, 0, len(screen_headers) - 1, "下一批名单｜按与种子相同的条件筛选（离线公式，不联网）", fmt["title"])
    ws.merge_range(1, 0, 1, len(screen_headers) - 1, "只填黄色输入列；是/否/待补证三选一。空数字/空日期不填否。成立日期用 Excel 日期。资料不足时先补证，不淘汰客户。", fmt["subtitle"])
    ws.merge_range(2, 0, 2, len(screen_headers) - 1, "命中=两项事实同现；未命中/待补证≠低价值。旧并集=上一轮原三条经营方式∪原三条行业规模画像；新三条=新1–新3；新4仅观察。", fmt["note"])
    ws.merge_range(3, 0, 3, len(screen_headers) - 1, "企业全称可用原始名单名称或核实后全称精确匹配种子；行业/规模用于复算旧画像。新4仅观察，不进入三条可报告组合。", fmt["small"])
    ws.write(4, 0, "输入列（黄色）", fmt["bold"])
    ws.merge_range(4, 1, 4, len(screen_headers) - 1, "是 / 否 / 待补证；待补证=未查询/空返回/字段未返回/部分页。数据空不填否。", fmt["small"])
    header_row = 5
    for col_index, (key, label, width) in enumerate(screen_headers):
        ws.write(header_row, col_index, label, fmt["header"])
        ws.set_column(col_index, col_index, width)
        if key in ("name", "industry", "size", "found") or key in ("branch", "invest", "invest_active", "domain", "site_function", "promotion", "hiring", "patent", "hightech"):
            ws.write_comment(header_row, col_index, "输入列：是/否/待补证；成立日期用日期格式；空不是否。", {"x_scale": 2.2, "y_scale": 1.2})
    first_data = header_row + 1  # 0-based; Excel row 7
    max_rows = 200
    seed_first = header_row + 1
    seed_last = header_row + len(rows)
    last_seed_col = xlsxwriter.utility.xl_col_to_name(len(seed_headers()) - 1)
    threshold = "'规则口径'!$B$7"

    def c(key: str, excel_row: int) -> str:
        return f"${col[key]}{excel_row}"

    for offset in range(max_rows):
        excel_row = first_data + offset + 1  # Excel row number
        row_index = first_data + offset
        for col_index, (key, _label, _width) in enumerate(screen_headers):
            if key in ("name", "industry", "size", "found", "branch", "invest", "invest_active",
                       "domain", "site_function", "promotion", "hiring", "patent", "hightech"):
                ws.write_blank(row_index, col_index, None, fmt["input"])
            else:
                ws.write_blank(row_index, col_index, None, fmt["formula"])
        # Old industry-size portraits.
        ws.write_formula(row_index, screen_headers.index(("seg_1", "", 0)) if False else list(col).index("seg_1"),
                         f'=IF({c("name", excel_row)}="","",IF(OR({c("industry", excel_row)}="",{c("size", excel_row)}=""),"待补证",IF(AND({c("industry", excel_row)}="批发和零售业",{c("size", excel_row)}="中型企业"),"命中","未命中")))',
                         fmt["formula"], "")
        ws.write_formula(row_index, list(col).index("seg_2"),
                         f'=IF({c("name", excel_row)}="","",IF(OR({c("industry", excel_row)}="",{c("size", excel_row)}=""),"待补证",IF(AND({c("industry", excel_row)}="租赁和商务服务业",{c("size", excel_row)}="中型企业"),"命中","未命中")))',
                         fmt["formula"], "")
        ws.write_formula(row_index, list(col).index("seg_3"),
                         f'=IF({c("name", excel_row)}="","",IF(OR({c("industry", excel_row)}="",{c("size", excel_row)}=""),"待补证",IF(AND({c("industry", excel_row)}="科学研究和技术服务业",{c("size", excel_row)}="大型企业"),"命中","未命中")))',
                         fmt["formula"], "")
        # Original three operating rules.
        ws.write_formula(row_index, list(col).index("prior_1"),
                         f'=IF({c("name", excel_row)}="","",IF(OR({c("branch", excel_row)}="否",AND(ISNUMBER({c("found", excel_row)}),{c("found", excel_row)}>{threshold})),"未命中",IF(AND({c("branch", excel_row)}="是",ISNUMBER({c("found", excel_row)}),{c("found", excel_row)}<={threshold}),"命中","待补证")))',
                         fmt["formula"], "")
        ws.write_formula(row_index, list(col).index("prior_2"),
                         f'=IF({c("name", excel_row)}="","",IF(OR({c("hiring", excel_row)}="否",{c("patent", excel_row)}="否"),"未命中",IF(AND({c("hiring", excel_row)}="是",{c("patent", excel_row)}="是"),"命中","待补证")))',
                         fmt["formula"], "")
        ws.write_formula(row_index, list(col).index("prior_3"),
                         f'=IF({c("name", excel_row)}="","",IF(OR({c("hightech", excel_row)}="否",{c("patent", excel_row)}="否"),"未命中",IF(AND({c("hightech", excel_row)}="是",{c("patent", excel_row)}="是"),"命中","待补证")))',
                         fmt["formula"], "")
        # New reportable rules + observation-only rule.
        ws.write_formula(row_index, list(col).index("new_1"),
                         f'=IF({c("name", excel_row)}="","",IF(OR({c("invest", excel_row)}="否",{c("branch", excel_row)}="否"),"未命中",IF(AND({c("invest", excel_row)}="是",{c("branch", excel_row)}="是"),"命中","待补证")))',
                         fmt["formula"], "")
        ws.write_formula(row_index, list(col).index("new_2"),
                         f'=IF({c("name", excel_row)}="","",IF(OR({c("invest", excel_row)}="否",AND(ISNUMBER({c("found", excel_row)}),{c("found", excel_row)}>{threshold})),"未命中",IF(AND({c("invest", excel_row)}="是",ISNUMBER({c("found", excel_row)}),{c("found", excel_row)}<={threshold}),"命中","待补证")))',
                         fmt["formula"], "")
        ws.write_formula(row_index, list(col).index("new_3"),
                         f'=IF({c("name", excel_row)}="","",IF(OR({c("promotion", excel_row)}="否",{c("domain", excel_row)}="否"),"未命中",IF(AND({c("promotion", excel_row)}="是",{c("domain", excel_row)}="是"),"命中","待补证")))',
                         fmt["formula"], "")
        ws.write_formula(row_index, list(col).index("new_4"),
                         f'=IF({c("name", excel_row)}="","",IF(OR({c("site_function", excel_row)}="否",{c("patent", excel_row)}="否"),"未命中",IF(AND({c("site_function", excel_row)}="是",{c("patent", excel_row)}="是"),"命中","待补证")))',
                         fmt["formula"], "")
        # Prior union.
        seg_cols = [col[key] for key in ("seg_1", "seg_2", "seg_3", "prior_1", "prior_2", "prior_3")]
        prior_union_formula = (
            f'=IF({c("name", excel_row)}="","",'
            f'IF(OR(' + ",".join(f'{col_name}{excel_row}="命中"' for col_name in seg_cols) + '),"旧并集命中",'
            f'IF(AND(' + ",".join(f'{col_name}{excel_row}="未命中"' for col_name in seg_cols) + '),"旧并集未命中","旧并集待补证")))'
        )
        ws.write_formula(row_index, list(col).index("prior_union"), prior_union_formula, fmt["formula"], "")
        # New union (three reportable only).
        new_cols = [col[key] for key in ("new_1", "new_2", "new_3")]
        new_formula = (
            f'=IF({c("name", excel_row)}="","",'
            f'IF(COUNTIF({new_cols[0]}{excel_row}:{new_cols[-1]}{excel_row},"命中")>0,"新规则命中",'
            f'IF(COUNTIF({new_cols[0]}{excel_row}:{new_cols[-1]}{excel_row},"待补证")>0,"新规则待补证","新规则未命中")))'
        )
        ws.write_formula(row_index, list(col).index("new_any"), new_formula, fmt["formula"], "")
        ws.write_formula(row_index, list(col).index("beyond"),
                         f'=IF({c("name", excel_row)}="","",IF({c("new_any", excel_row)}="新规则命中",IF({c("prior_union", excel_row)}="旧并集未命中","是",IF({c("prior_union", excel_row)}="旧并集命中","否","无法判断")),"—"))',
                         fmt["formula"], "")
        # Prompt priority: new hits, old hits, pending, else generic.
        prompt_items = [
            (f'{c("new_1", excel_row)}="命中"', "被投企业与在营分支之间的资金如何归集、调度和对账？投资款与经营回款是否分账户？"),
            (f'{c("new_2", excel_row)}="命中"', "成立年限已确认；对外投资资金来自哪个主体、分红/退出资金如何回流？"),
            (f'{c("new_3", excel_row)}="命中"', "官网由哪个主体运营、在哪些渠道投放？推广费用与销售收款如何结算？"),
            (f'{c("new_4", excel_row)}="命中"', "官网案例/产品/方案/招商由谁维护？专利投入形成的产品收入和回款节奏如何？"),
            (f'{c("prior_1", excel_row)}="命中"', "分支回款由当地归集还是上划总部？哪些支出由分公司账户支付？"),
            (f'{c("prior_2", excel_row)}="命中"', "研发、验收回款与日常开支是否分账户？工资、采购和客户回款分别经哪个主体结算？"),
            (f'{c("prior_3", excel_row)}="命中"', "研发/知识产权投入与验收回款是否分账户？政府补助、研发费用和主营回款如何区分？"),
            (f'COUNTIF({c("new_1", excel_row)}:{c("new_4", excel_row)},"待补证")+COUNTIF({c("prior_1", excel_row)}:{c("prior_3", excel_row)},"待补证")>0',
             "先补证：补齐待补证项；不因资料缺失淘汰客户，不把待补证当否。"),
        ]
        pending_condition, pending_text = prompt_items[-1]
        nested = f'IF({pending_condition},"{pending_text}","本表组合均未命中；按普通经营访谈，不据此判低价值。")'
        for condition, value in reversed(prompt_items[:-1]):
            nested = f'IF({condition},"{value}",{nested})'
        ws.write_formula(row_index, list(col).index("prompt"), f'=IF({c("name", excel_row)}="","",{nested})', fmt["formula"], "")
        # Exact seed match and seed rule.
        seed_formula = (
            f'=IF({c("name", excel_row)}="","",IF(SUMPRODUCT(--EXACT(TRIM({c("name", excel_row)}),\'种子企业\'!$B${seed_first}:$B${seed_last}))'
            f'+SUMPRODUCT(--EXACT(TRIM({c("name", excel_row)}),\'种子企业\'!$C${seed_first}:$C${seed_last}))>0,"已知种子","未匹配"))'
        )
        ws.write_formula(row_index, list(col).index("seed"), seed_formula, fmt["formula"], "")
        seed_rule_formula = (
            f'=IF({c("name", excel_row)}="","",IFERROR(INDEX(\'种子企业\'!${last_seed_col}${seed_first}:${last_seed_col}${seed_last},'
            f'MATCH({c("name", excel_row)},\'种子企业\'!$B${seed_first}:$B${seed_last},0)),'
            f'IFERROR(INDEX(\'种子企业\'!${last_seed_col}${seed_first}:${last_seed_col}${seed_last},MATCH({c("name", excel_row)},\'种子企业\'!$C${seed_first}:$C${seed_last},0)),"")))'
        )
        ws.write_formula(row_index, list(col).index("seed_rule"), seed_rule_formula, fmt["formula"], "")
        ws.write_formula(row_index, list(col).index("boundary"),
                         f'=IF({c("name", excel_row)}="","","命中=两项事实同现；未命中/待补证≠低价值；不预测存款、不用司法事件评分。")',
                         fmt["formula"], "")
    # Validation and formatting.
    ws.data_validation(first_data, 4, first_data + max_rows - 1, 12, {
        "validate": "list", "source": ["是", "否", "待补证"], "ignore_blank": True,
        "input_title": "三态事实", "input_message": "是/否/待补证；空不是否。",
        "error_title": "只填三态", "error_message": "请输入 是、否 或 待补证。",
    })
    ws.data_validation(first_data, 2, first_data + max_rows - 1, 2, {
        "validate": "list", "source": list(STANDARD_SIZES), "ignore_blank": True,
        "input_title": "标准规模", "input_message": "仅标准四档；非标准口径请留空并先补证。",
    })
    ws.data_validation(first_data, 3, first_data + max_rows - 1, 3, {
        "validate": "date", "criteria": ">=", "value": date(1900, 1, 1), "ignore_blank": True,
        "input_title": "成立日期", "input_message": "用 Excel 日期；不要填文本。",
    })
    for key in ("seg_1", "seg_2", "seg_3", "prior_1", "prior_2", "prior_3", "new_1", "new_2", "new_3", "new_4", "prior_union", "new_any", "beyond"):
        column = col[key]
        rng = f"{column}{first_data + 1}:{column}{first_data + max_rows}"
        ws.conditional_format(rng, {"type": "formula", "criteria": f'=${column}{first_data + 1}="命中"', "format": fmt["hit"]})
        ws.conditional_format(rng, {"type": "formula", "criteria": f'=${column}{first_data + 1}="未命中"', "format": fmt["miss"]})
        ws.conditional_format(rng, {"type": "formula", "criteria": f'=${column}{first_data + 1}="待补证"', "format": fmt["pending"]})
    ws.autofilter(header_row, 0, header_row + max_rows, len(screen_headers) - 1)
    ws.freeze_panes(header_row + 1, 3)
    ws.set_landscape()
    ws.set_paper(9)
    ws.fit_to_pages(1, 0)
    ws.set_margins(0.3, 0.3, 0.4, 0.4)
    ws.set_header("&L下一批筛选（公式；离线）&R规则口径见「规则口径」")
    ws.set_footer("&L待补证≠否；未命中≠低价值&R第 &P/&N 页")
    ws.set_tab_color("#D6B656")

    workbook.close()


def write_audit(summary: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], path: Path) -> None:
    payload = audit_payload(summary, rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".writing")
    with tmp.open("w", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=1, allow_nan=False)
        stream.write("\n")
    tmp.replace(path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="从一份不可变合并 report.json 生成全部正样本客户的离线经营事实速览（HTML+XLSX+审计 JSON）。",
    )
    parser.add_argument("--input", required=True, type=Path, help="合并后的 report.json（只读）")
    parser.add_argument("--output-dir", required=True, type=Path, help="产物目录（不会写回源报告目录）")
    parser.add_argument("--positive-seeds", action="store_true", help="确认名单全部为用户认定的优质种子；未提供则拒绝运行")
    parser.add_argument("--salt", default=DEFAULT_SALT, help=f"分半盐，默认 {DEFAULT_SALT}")
    parser.add_argument("--title", default="", help="可选标题（仅影响展示，不改变规则）")
    parser.add_argument("--audit-json", type=Path, default=None, help="可选审计 JSON 路径；默认 <output-dir>/operating_brief_audit.json")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    os.umask(0o077)
    if not args.positive_seeds:
        print("拒绝运行：必须显式加 --positive-seeds，确认名单全部为用户认定的优质种子。", file=sys.stderr)
        return 2
    input_path = args.input.expanduser().resolve()
    if not input_path.is_file():
        print(f"输入报告不存在：{input_path}", file=sys.stderr)
        return 2
    output_dir = args.output_dir.expanduser().resolve()
    if output_dir == OUTPUT.resolve() or not output_dir.is_relative_to(OUTPUT.resolve()):
        parser.error("经营简报必须发布在当前 Skill 的 output/<批次>/ 内。")
    if output_dir == input_path.parent or output_dir.is_relative_to(input_path.parent):
        print("拒绝运行：--output-dir 不能位于源报告目录内；请指定独立的产物目录。", file=sys.stderr)
        return 2
    # Publish only after checking all paths and the eligibility of the protocol.
    report = load_report(input_path)
    subject = report.get("subject") or {}
    period = ((report.get("core_analysis") or {}).get("confirmed_scope") or {}).get("period") or {}
    if ("存款" not in str(subject.get("business") or "")
            or (period.get("start_month"), period.get("end_month")) != ("2024-01", "2025-12")):
        parser.error("此命令复算对公存款种子客户的 2024–2025 固定对照口径；其他业务或期间请用该快照的全景画像，另定规则。")
    as_of = as_of_date(report)
    core = report.get("core_analysis") or {}
    index = EvidenceIndex(core)
    rows, context = build_subjects(report, index, as_of, args.salt)
    digest = json_digest(input_path)
    summary = summarize(report, index, rows, context, as_of, args.salt, input_path, digest)
    if not all(summary["rules"][k]["threshold_met"]
               for k in ("new_invest_branch", "new_invest_age", "new_promotion_domain")):
        parser.error("该名单未在两半样本中复现三条存款对照规则；不把未复现的规则发布为筛选条件。请保留全景画像。")
    if args.title:
        summary["display_title"] = args.title
    html_path = output_dir / "operating_brief.html"
    xlsx_path = output_dir / "operating_brief.xlsx"
    if args.audit_json:
        audit_candidate = args.audit_json.expanduser()
        audit_path = (audit_candidate if audit_candidate.is_absolute() else output_dir / audit_candidate).resolve()
        if not audit_path.is_relative_to(output_dir):
            print("拒绝运行：--audit-json 必须位于 --output-dir 下，避免写回源目录。", file=sys.stderr)
            return 2
    else:
        audit_path = output_dir / "operating_brief_audit.json"
    if audit_path.suffix.lower() != ".json" or audit_path.is_relative_to(input_path.parent):
        parser.error("审计文件必须是独立输出目录中的 JSON，不得写入源报告目录。")
    if any(p.exists() for p in (html_path, xlsx_path, audit_path)):
        parser.error("该目录已存在交付物；请选用新的版本目录，不覆盖历史结果。")
    output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    render_html(summary, rows, html_path)
    xlsx_tmp = xlsx_path.with_name(xlsx_path.name + ".writing")
    write_xlsx(summary, rows, index, xlsx_tmp)
    xlsx_tmp.replace(xlsx_path)
    write_audit(summary, rows, audit_path)
    print(json.dumps({
        "html": str(html_path),
        "xlsx": str(xlsx_path),
        "audit": str(audit_path),
        "n": summary["n"],
        "prior_union": summary["prior_union"]["count"],
        "new_union": summary["new_union"]["count"],
        "beyond_prior": summary["beyond_prior"]["count"],
        "combined_union": summary["combined_union"]["count"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

