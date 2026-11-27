"""Chapter 6 explainable cohorts and chapter 7 application panels.

The module is a deterministic projection of the frozen portfolio context.  It
never queries the network, trains a model, or turns a missing record into a
negative.  A cohort is published only when its definition comes from an
observed source field and at least one independent, non-definition field can
be compared against a same-source comparable remainder with both denominators.

Two levels are deliberately separated:

* core cohorts (``cohorts``) rebuild their members from positive observations
  and state the unknown/truncated remainder in ``coverage_note``;
* candidate panels (in ``segment_panels``) may show joint positive records
  without a comparable negative group.  They are observations for interviews,
  not published customer types.

Chapter 7 panels are business hypotheses.  Every factual row still points to
real subjects and sources; the panel ``interpretation`` says explicitly that
needs, budgets, account ownership and value labels are not observed.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict

from portfolio_facts import panel


# Public product ids used by the existing portrait routes.  They identify the
# source contract, not this particular roster or period.
BASE_PID = "66dbccbec7a7e3460f5e613f"
TAG_PID = "669e531ce1fd7bff82321d8d"
PRODUCT_PID = "66c33eff3c0917a9a02feb6f"
SIZE_PID = "67f395f086f49583db6a7939"
INVESTMENT_PID = "669e5ee54efb02e6f96c7c9c"
BRANCH_PID = "669fa757c629692bdb8d80b7"
PROMOTION_PID = "66c33eff3c0917a9a02febdd"
WEBSITE_PID = "66bf124bf134a4c21b4fc2cb"
WORKFORCE_PID = "66a25a5fc9953b6f556f310c"
PROJECTS_PID = "66bf124bf134a4c21b4fc2fa"
PATENT_PID = "66d5b7df537c3f61d646c230"
RECRUITING_PID = "66b338e274bf098447db7f09"
CHANNEL_PID = "66b71b498dd25dbfbe8b0a90"
TRADE_PID = "66c9a953268e9d7292c1a928"
FACTORY_PID = "66aa4eac4bb1f40b86c46ebd"

CANONICAL_SIZES = ("大型企业", "中型企业", "小型企业", "微型企业")

# Six reusable business variants from the report blueprint.  This is a
# taxonomy of how a user can describe a business, not the customer's concrete
# business, product or period.
_BUSINESS_VARIANTS = (
    (
        "deposit",
        "对公存款与结算",
        (
            "存款", "储蓄", "对公", "银行", "结算", "账户",
            "理财", "授信", "贷款", "日均", "资金归集",
        ),
    ),
    (
        "industrial",
        "工业设备与生产服务",
        (
            "工业设备", "设备", "制造", "工厂", "生产", "工艺", "产线",
            "机械", "加工",
        ),
    ),
    (
        "software",
        "软件与数字化服务",
        (
            "软件", "数字化", "信息化", "系统集成", "saas", "应用程序",
            "平台开发", "信息系统",
        ),
    ),
    (
        "marketing",
        "营销与品牌服务",
        (
            "营销", "品牌", "广告", "传播", "推广", "创意", "媒介",
        ),
    ),
    (
        "crossborder",
        "跨境物流与外贸服务",
        (
            "跨境", "外贸", "物流", "货运", "国际货代", "海关", "出口",
            "进口", "海外", "清关",
        ),
    ),
    (
        "workforce",
        "用工与人力服务",
        (
            "用工", "人力", "招聘", "劳务", "薪酬", "人力资源", "外包",
        ),
    ),
)


class _Evidence:
    """Cached field scans with explicit known/positive/evidence sets."""

    def __init__(self, ctx, profiles):
        self.ctx = ctx
        self.profiles = profiles
        self.ids = set(getattr(ctx, "ids", ()) or ())
        self._field_cache: dict[tuple[str, str], dict] = {}
        self._scope_cache: dict[str, set[str]] = {}

        self.investment_known, self.investment_pos = self._scan(
            INVESTMENT_PID, "total", "numeric"
        )
        self.branch_known, self.branch_pos = self._scan(
            BRANCH_PID, "total", "numeric"
        )
        self.promotion_known, self.promotion_pos = self._scan(
            PROMOTION_PID, "prmtLinksNumber", "numeric"
        )
        self.workforce_known, self.workforce_pos = self._scan(
            WORKFORCE_PID, "oldAgeInsuranceNum", "numeric"
        )
        self.projects_known, self.projects_pos = self._scan(
            PROJECTS_PID, "resultList.role", "any"
        )
        self.patents_known, self.patents_pos = self._scan(
            PATENT_PID, "patentTypeStat", "structure"
        )
        self.channel_known, self.channel_pos = self._scan(
            CHANNEL_PID, "channelTypeList", "any"
        )
        self.recruiting_known, self.recruiting_pos = self._scan(
            RECRUITING_PID, "resultList.recruitingName", "any"
        )
        self.trade_known, self.trade_pos = self._scan(
            TRADE_PID, "resultList.tradeTime", "any"
        )
        self.factory_known, self.factory_pos = self._scan(
            FACTORY_PID, "factoryTypeList", "any"
        )
        website_fields = ("domainSolution", "domainCustomerCase", "domainMerchant")
        union_reader = getattr(ctx, "boolean_union", None)
        if callable(union_reader):
            website_positive, website_negative = union_reader(WEBSITE_PID, website_fields)
            self.website_true = set(website_positive or ())
            self.website_known = self.website_true | set(website_negative or ())
        else:  # compatibility for contexts predating boolean_union
            self.website_known, self.website_true = self._scan_bools(WEBSITE_PID, website_fields)
        self._base_l1 = self._observed_string(BASE_PID, "industry.firstIndustry")
        self._base_l2 = self._observed_string(BASE_PID, "industry.secondIndustry")
        self._base_city = self._observed_string(BASE_PID, "addressValue.city")
        self.workforce_year = {}
        for sid, rows in self._rows(WORKFORCE_PID, "year").items():
            if sid not in self.ids:
                continue
            for row in rows or ():
                if row.get("status") == "observed" and not _blank(row.get("raw_value")):
                    self.workforce_year[sid] = _text(row.get("raw_value"))

    # ------------------------------------------------------------------ field
    def _rows(self, pid: str, field: str) -> dict:
        key = (pid, field)
        if key not in self._field_cache:
            data = {}
            reader = getattr(self.ctx, "field", None)
            if callable(reader):
                try:
                    data = reader(pid, field)
                except (KeyError, TypeError, ValueError):
                    data = {}
            self._field_cache[key] = data if isinstance(data, dict) else {}
        return self._field_cache[key]

    def _scan(self, pid, field, kind, fallback=()):
        known, positive = set(), set()
        for source_field in (field, *fallback):
            for sid, rows in self._rows(pid, source_field).items():
                if sid not in self.ids:
                    continue
                for row in rows or ():
                    status = row.get("status")
                    raw = row.get("raw_value")
                    if kind == "numeric":
                        if status not in ("observed", "zero"):
                            continue
                        number = _number(raw)
                        if number is None:
                            continue
                        known.add(sid)
                        if number > 0:
                            positive.add(sid)
                    elif kind == "any":
                        if status != "observed" or _blank(raw):
                            continue
                        known.add(sid)
                        positive.add(sid)
                    elif kind == "structure":
                        if status != "observed":
                            continue
                        known.add(sid)
                        if _has_positive_number(raw):
                            positive.add(sid)
                    else:  # pragma: no cover - programming error
                        raise ValueError(f"unknown scan kind: {kind}")
        return known, positive

    def _scan_bools(self, pid, fields):
        """OR of exact true flags; a false negative needs all three flags read.

        A true on any one flag is already enough to assert "at least one module
        true".  Missing flags are never converted to false; an all-false
        negative is admitted only when every configured flag was observed false.
        """
        known, positive = set(), set()
        per_subject = defaultdict(dict)
        for field in fields:
            for sid, rows in self._rows(pid, field).items():
                if sid not in self.ids:
                    continue
                for row in rows or ():
                    if row.get("status") != "observed":
                        continue
                    value = _boolean(row.get("raw_value"))
                    if value is None:
                        continue
                    per_subject[sid][field] = value
        for sid, values in per_subject.items():
            if any(values.values()):
                known.add(sid)
                positive.add(sid)
            elif len(values) == len(fields) and not any(values.values()):
                known.add(sid)
        return known, positive

    # ----------------------------------------------------------------- scopes
    def applicable(self, pid: str) -> set[str]:
        key = f"applicable:{pid}"
        if key not in self._scope_cache:
            value = set()
            reader = getattr(self.ctx, "scope", None)
            if callable(reader):
                try:
                    value = set(reader(pid) or ())
                except (KeyError, TypeError, ValueError):
                    value = set()
            self._scope_cache[key] = value & self.ids
        return self._scope_cache[key]

    def queried(self, pid: str) -> set[str]:
        if pid not in self._scope_cache:
            value = set()
            reader = getattr(self.ctx, "queried", None)
            if callable(reader):
                try:
                    value = set(reader(pid) or ())
                except (KeyError, TypeError, ValueError):
                    value = set()
            self._scope_cache[pid] = value & self.ids
        return self._scope_cache[pid]

    def covered(self, pid: str) -> set[str]:
        key = f"covered:{pid}"
        if key not in self._scope_cache:
            value = set()
            reader = getattr(self.ctx, "covered", None)
            if callable(reader):
                try:
                    value = set(reader(pid) or ())
                except (KeyError, TypeError, ValueError):
                    value = set()
            self._scope_cache[key] = value & self.ids
        return self._scope_cache[key]

    def scope(self, pid: str) -> set[str]:
        return self.applicable(pid) or self.queried(pid) or self.covered(pid)

    def _observed_string(self, pid, field):
        values = {}
        for sid, rows in self._rows(pid, field).items():
            if sid not in self.ids:
                continue
            for row in rows or ():
                if row.get("status") == "observed" and not _blank(row.get("raw_value")):
                    values[sid] = _text(row.get("raw_value"))
                    break
        return values

    # -------------------------------------------------------------- evidence
    def term_evidence(self, sid: str, term: str) -> list[str]:
        found = []
        for pid, field in ((TAG_PID, "businessTags"), (PRODUCT_PID, "tagNames")):
            for eid in self._containing_evidence(pid, field, sid, term):
                if eid not in found:
                    found.append(eid)
        return found

    def term_sources(self, sid: str, term: str) -> list[tuple[str, str]]:
        sources = []
        for pid, field in ((TAG_PID, "businessTags"), (PRODUCT_PID, "tagNames")):
            if self._containing_evidence(pid, field, sid, term):
                sources.append((pid, field))
        return sources

    def role_evidence(self, sid: str, role: str) -> list[str]:
        return self._containing_evidence(TAG_PID, "enterpriseClassification", sid, role)

    def _containing_evidence(self, pid, field, sid, term):
        found = []
        for row in self._rows(pid, field).get(sid, []) or ():
            raw = row.get("raw_value")
            display = row.get("display_value")
            values = raw if isinstance(raw, (list, tuple, set)) else (raw, display)
            if any(term in str(item) for item in values if item is not None):
                eid = row.get("evidence_id")
                if eid and eid not in found:
                    found.append(eid)
        return found

    def base_evidence(self, sid: str, field: str) -> list[str]:
        found = []
        for row in self._rows(BASE_PID, field).get(sid, []) or ():
            eid = row.get("evidence_id")
            if eid and eid not in found:
                found.append(eid)
        return found

    # ---------------------------------------------------------------- fields
    def size_of(self, sid: str) -> str:
        profile = self.profiles.get(sid) or {}
        value = _text(profile.get("size"))
        if value in CANONICAL_SIZES:
            return value
        # The parent is expected to normalise ``size`` to enterprisesSize.
        # A defensive fallback keeps a raw auxiliary band from becoming a
        # fourth size tier if the profile key was not normalised yet.
        for row in self._rows(SIZE_PID, "enterpriseSize").get(sid, []) or ():
            if row.get("status") == "observed":
                value = _text(row.get("raw_value"))
                if value in CANONICAL_SIZES:
                    return value
        return ""

    def industry_l1(self, sid: str) -> str:
        profile = self.profiles.get(sid) or {}
        return _text(profile.get("industry_l1")) or self._base_l1.get(sid, "")

    def industry_l2(self, sid: str) -> str:
        profile = self.profiles.get(sid) or {}
        return _text(profile.get("industry_l2")) or self._base_l2.get(sid, "")

    def city(self, sid: str) -> str:
        profile = self.profiles.get(sid) or {}
        return _text(profile.get("city")) or self._base_city.get(sid, "")

    def name(self, sid: str) -> str:
        profile = self.profiles.get(sid) or {}
        return _text(profile.get("enterprise_name") or profile.get("name")) or sid


# --------------------------------------------------------------------- text


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def _blank(value) -> bool:
    if value is None:
        return True
    if isinstance(value, (str, bytes)):
        return not value.strip()
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) == 0
    return False


def _number(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    raw = str(value).strip().replace(",", "")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _boolean(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    raw = _text(value).lower()
    if raw in ("true", "1", "是", "有", "yes"):
        return True
    if raw in ("false", "0", "否", "无", "no"):
        return False
    return None


def _has_positive_number(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value > 0
    if isinstance(value, dict):
        return any(_has_positive_number(item) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(_has_positive_number(item) for item in value)
    return False


def _tokens(value) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        items = value
    else:
        items = re.split(r"[，,、;；/|]+", _text(value))
    return [str(item).strip() for item in items if str(item).strip()]


def _keyword_list(profile) -> list[str]:
    value = profile.get("keywords")
    if isinstance(value, str):
        value = _tokens(value)
    return [str(item).strip() for item in value or () if str(item).strip()]


def _tags_complete(profile) -> bool:
    return bool(profile.get("keywords_complete")) and not bool(profile.get("keywords_truncated"))


def _stable_key(prefix: str, text: str) -> str:
    return f"{prefix}{hashlib.sha1(text.encode('utf-8')).hexdigest()[:12]}"


def _size_pair(group_counter: Counter, group_denom: int, rest_counter: Counter, rest_denom: int):
    """Pick the group's most common size tier for one readable contrast.

    The chosen tier is the largest group count, broken by the canonical size
    order.  The function never invents a tier: it only returns values present
    in the two counters.
    """
    labels = [
        label for label in CANONICAL_SIZES
        if group_counter.get(label) or rest_counter.get(label)
    ]
    if not labels or group_denom <= 0 or rest_denom <= 0:
        return None
    chosen = max(
        labels,
        key=lambda label: (group_counter.get(label, 0), -CANONICAL_SIZES.index(label)),
    )
    return (
        chosen,
        group_counter.get(chosen, 0),
        rest_counter.get(chosen, 0),
        group_denom,
        rest_denom,
    )


def _size_contrast(
    group_counter, group_denom, rest_counter, rest_denom, *, rest_label="其余"
) -> str:
    pair = _size_pair(group_counter, group_denom, rest_counter, rest_denom)
    if pair is None:
        return ""
    chosen, group_hits, rest_hits, group_denom, rest_denom = pair
    group_share = group_hits / group_denom
    rest_share = rest_hits / rest_denom
    if abs(group_share - rest_share) <= 0.05:
        tail = (
            f"两边比例接近（{group_share:.0%} 对 {rest_share:.0%}），"
            "不能拿这一档区分两组。"
        )
    else:
        tail = (
            f"这是本名单的一次对照（{group_share:.0%} 对 {rest_share:.0%}），"
            "不作统计或因果结论。"
        )
    return (
        f"这组 {group_denom} 家有规模档位，{chosen} {group_hits} 家"
        f"（{group_hits}/{group_denom}）；{rest_label} {rest_denom} 家有规模档位，"
        f"{chosen} {rest_hits} 家（{rest_hits}/{rest_denom}）。{tail}"
    )


def _size_difference(
    group_counter, group_denom, rest_counter, rest_denom, *, rest_label="其余"
) -> str:
    pair = _size_pair(group_counter, group_denom, rest_counter, rest_denom)
    if pair is None:
        return ""
    chosen, group_hits, rest_hits, group_denom, rest_denom = pair
    group_share = group_hits / group_denom
    rest_share = rest_hits / rest_denom
    if abs(group_share - rest_share) <= 0.05:
        return (
            f"规模上，这组与{rest_label}接近：{chosen} {group_hits}/{group_denom} 对 "
            f"{rest_hits}/{rest_denom}；这不足以把这组单独区分开。"
        )
    return (
        f"规模上，{chosen} {group_hits}/{group_denom} 对 {rest_hits}/{rest_denom}；"
        "这是本名单里的一次对照，不作统计或因果结论。"
    )


def _industry_difference(group_counter, group_denom, rest_counter, rest_denom) -> str:
    labels = sorted(set(group_counter) | set(rest_counter))
    if not labels or group_denom <= 0 or rest_denom <= 0:
        return ""
    chosen = max(
        labels,
        key=lambda label: (
            abs(group_counter.get(label, 0) / group_denom
                - rest_counter.get(label, 0) / rest_denom),
            group_counter.get(label, 0),
            label,
        ),
    )
    group_hits = group_counter.get(chosen, 0)
    rest_hits = rest_counter.get(chosen, 0)
    contrast = (
        f"登记行业上，这组 {group_denom} 家里{chosen} {group_hits} 家"
        f"（{group_hits}/{group_denom}）；其余 {rest_denom} 家里{chosen} "
        f"{rest_hits} 家（{rest_hits}/{rest_denom}）。"
    )
    if not group_hits:
        contrast += "这个行业主要出现在其余企业，这组里没有。"
    elif not rest_hits:
        contrast += "两组行业构成不同，但登记行业不等于实际生产环节。"
    else:
        contrast += "两组都有这个行业，不能把它当成这组独有。"
    return contrast


def _modal_combo(ids, value_getter, fields):
    """Hierarchical mode: modal first field, then modal next field within it."""
    selected = list(ids)
    combo = []
    for field in fields:
        values = Counter(value_getter(sid, field) for sid in selected)
        if not values:
            combo.append("")
            continue
        ordered = sorted(values.items(), key=lambda item: (-item[1], item[0]))
        value = ordered[0][0]
        combo.append(value)
        narrowed = [sid for sid in selected if value_getter(sid, field) == value]
        if narrowed:
            selected = narrowed
    return tuple(combo)


def _representative(ids, evidence: _Evidence, profiles, fields=("industry_l1", "size")):
    ids = sorted(ids)
    if not ids:
        return None, None
    combo = _modal_combo(ids, lambda sid, field: _profile_value(evidence, profiles, sid, field), fields)
    candidates = []
    for sid in ids:
        values = tuple(_profile_value(evidence, profiles, sid, field) for field in fields)
        if values == combo:
            candidates.append(sid)
    sid = sorted(candidates or ids, key=lambda value: (evidence.name(value), value))[0]
    pieces = []
    for field, value in zip(fields, combo):
        if value:
            pieces.append("规模档" if field == "size" else "行业门类" if field == "industry_l1" else field)
            pieces[-1] = f"{pieces[-1]}“{value}”"
    if pieces:
        why = "这家企业落在最常见的组合里：" + "、".join(pieces) + "。"
    else:
        why = "这家企业属于这组已经看到的成员。"
    why += "选它只为对照这个组合，不代表业务最大、记录最多或价值最高。"
    return sid, why


def _profile_value(evidence: _Evidence, profiles, sid, field):
    if field == "size":
        return evidence.size_of(sid)
    if field == "industry_l1":
        return evidence.industry_l1(sid)
    if field == "industry_l2":
        return evidence.industry_l2(sid)
    if field == "city":
        return evidence.city(sid)
    return _text((profiles.get(sid) or {}).get(field))


def _internal_counterexample(ids, evidence: _Evidence, profiles, modal_combo):
    fields = ("industry_l1", "size")
    for sid in sorted(ids, key=lambda value: (evidence.name(value), value)):
        values = tuple(_profile_value(evidence, profiles, sid, field) for field in fields)
        if values == modal_combo:
            continue
        if not values[0] and not values[1]:
            continue
        industry = values[0] or "行业没有记录"
        size = values[1] or "规模没有记录"
        return {
            "subject_id": sid,
            "enterprise_name": evidence.name(sid),
            "why": (
                f"也在这组里，但登记行业门类为“{industry}”、规模为“{size}”，"
                "和这组最常见的组合不同；同一组里并不都是同一个行业或规模，"
                "不能拿一个代表概括全部。"
            ),
        }
    return None


def _external_counterexample(rest, evidence: _Evidence, profiles, modal_combo):
    fields = ("industry_l1", "size")
    ordered = sorted(rest, key=lambda value: (evidence.name(value), value))
    candidates = []
    for sid in ordered:
        values = tuple(_profile_value(evidence, profiles, sid, field) for field in fields)
        if modal_combo and values == modal_combo:
            candidates.append((0, sid, values))
        elif modal_combo and values[0] == modal_combo[0] and values[0]:
            candidates.append((1, sid, values))
        elif modal_combo and values[1] == modal_combo[1] and values[1]:
            candidates.append((2, sid, values))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], evidence.name(item[1]), item[1]))
    _rank, sid, values = candidates[0]
    industry = values[0] or "行业没有记录"
    size = values[1] or "规模没有记录"
    return {
        "subject_id": sid,
        "enterprise_name": evidence.name(sid),
        "why": (
            f"不在这组，但登记行业门类为“{industry}”、规模为“{size}”；"
            "这些特征不是这组独有，不能反过来证明一家企业一定属于这组，"
            "也不能拿来当业务需求。"
        ),
    }


def _cohort_payload(
    *,
    cohort_key,
    title,
    rule,
    description,
    subject_ids,
    sources,
    differences,
    counterexamples,
    questions,
    coverage_note,
    representative_subject_ids,
    member_evidence,
    representatives=None,
):
    evidence_ids = []
    for sid in sorted(subject_ids):
        for eid in (member_evidence.get(sid) or ()):
            if eid not in evidence_ids:
                evidence_ids.append(eid)
    return {
        "cohort_key": cohort_key,
        "title": title,
        "source": "rule",
        "rule": rule,
        "description": description,
        "subject_ids": sorted(set(subject_ids)),
        "N": len(set(subject_ids)),
        "differences": [text for text in differences if text],
        "counterexamples": [item for item in counterexamples if item],
        "questions": questions,
        "coverage_note": coverage_note,
        "evidence_ids": evidence_ids,
        "representative_subject_ids": list(representative_subject_ids),
        "member_evidence": {sid: list(member_evidence.get(sid) or ()) for sid in sorted(subject_ids)},
        "sources": [{"product_id": pid, "source_field": field} for pid, field in sources],
        "representatives": list(representatives or ()),
    }


# ---------------------------------------------------------------- cohort role


def _role_cohort(ctx, evidence: _Evidence, profiles, fact_panels):
    observed = {}
    roles_by_subject = {}
    for sid, profile in profiles.items():
        roles = _tokens(profile.get("enterprise_classification"))
        if roles:
            observed[sid] = profile
            roles_by_subject[sid] = roles
    production = {sid for sid, roles in roles_by_subject.items() if any("生产型" in role for role in roles)}
    rest = set(observed) - production
    if len(production) < 4 or len(rest) < 3:
        return None, None

    size_group = Counter(evidence.size_of(sid) for sid in production if evidence.size_of(sid))
    size_rest = Counter(evidence.size_of(sid) for sid in rest if evidence.size_of(sid))
    group_known_size = sum(size_group.values())
    rest_known_size = sum(size_rest.values())

    group_l1 = Counter(evidence.industry_l1(sid) for sid in production if evidence.industry_l1(sid))
    rest_l1 = Counter(evidence.industry_l1(sid) for sid in rest if evidence.industry_l1(sid))
    group_known_l1 = sum(group_l1.values())
    rest_known_l1 = sum(rest_l1.values())

    modal = _modal_combo(production, lambda sid, field: _profile_value(evidence, profiles, sid, field),
                         ("industry_l1", "size"))
    representative, representative_why = _representative(production, evidence, profiles)
    counterexamples = []
    internal = _internal_counterexample(production, evidence, profiles, modal)
    if internal:
        internal["evidence_ids"] = list(evidence.role_evidence(internal["subject_id"], "生产型"))
        counterexamples.append(internal)
    external = _external_counterexample(rest, evidence, profiles, modal)
    if external:
        external["evidence_ids"] = list(evidence.base_evidence(external["subject_id"], "industry.firstIndustry"))
        counterexamples.append(external)

    member_evidence = {
        sid: evidence.role_evidence(sid, "生产型") for sid in sorted(production)
    }
    unknown = len(profiles) - len(observed)
    differences = [_industry_difference(group_l1, group_known_l1, rest_l1, rest_known_l1)]
    description = (
        f"这 {len(production)} 家的来源标签里都写了“生产型”。这个标签在名单里只有 "
        f"{len(observed)} 家能读到：{len(production)} 家写了“生产型”，另外 {len(rest)} 家没有写；"
        f"其余 {unknown} 家没有返回。没有写或没有返回，都不能当成“非生产型”。"
        "标签只说明来源怎么分类，不代表企业真的自产、做什么工序或产能多大。"
    )
    coverage_note = (
        f"标签能读到 {len(observed)} 家，另外 {unknown} 家没有返回；没有把没返回的算成“非生产型”。"
        f"规模档位：这 {len(production)} 家里 {group_known_size} 家有，其余 {len(rest)} 家里 "
        f"{rest_known_size} 家有；行业门类：两边分别 {group_known_l1} 家、{rest_known_l1} 家有。"
    )
    cohort = _cohort_payload(
        cohort_key="seg_role_production",
        title="来源角色含生产型的企业",
        rule="企业标签.enterpriseClassification 已观察且包含“生产型”",
        description=description,
        subject_ids=production,
        sources=[(TAG_PID, "enterpriseClassification")],
        differences=differences,
        counterexamples=counterexamples,
        questions=[
            f"这 {len(production)} 家里，哪些是自己生产，哪些只是标签里写了“生产型”？",
            "同一家企业会不会既生产又采购，不同产品线的角色不一样？",
            "如果按实际工序而不是来源标签重新分组，这组会怎么变？",
        ],
        coverage_note=coverage_note,
        representative_subject_ids=[representative] if representative else [],
        member_evidence=member_evidence,
        representatives=[{
            "subject_id": representative,
            "enterprise_name": evidence.name(representative),
            "why": representative_why,
            "evidence_ids": list(member_evidence.get(representative) or ()),
        }] if representative else [],
    )

    categories = [label for label in CANONICAL_SIZES if label in size_group or label in size_rest]
    rows = _matrix_rows(
        ctx, evidence, production, rest, "size", categories,
        group_label=f"来源角色含生产型（{len(production)} 家）",
        rest_label=f"来源角色不含生产型（{len(rest)} 家）",
    )
    size_categories = [label for label in CANONICAL_SIZES if label in size_group or label in size_rest]
    finding = (
        _size_contrast(size_group, group_known_size, size_rest, rest_known_size)
        or "这组的规模档位不够做对照，暂时只保留原始计数。"
    )
    comparison = panel(
        "seg_role_production_size",
        "生产型标签与企业规模：两组对照",
        finding,
        rows=rows,
        sources=[(SIZE_PID, "enterpriseSize"), (BASE_PID, "industry.firstIndustry")],
        period=_period(ctx),
        limit=(
            f"规模档位：这 {len(production)} 家里 {group_known_size} 家有，其余 "
            f"{len(rest)} 家里 {rest_known_size} 家有；没有档位的没有补成某一档。"
            f"标签没有返回的 {unknown} 家不进对照，也不能算“非生产型”。"
        ),
        interpretation=(
            "这张矩阵只说明两组的规模构成，不能说明产能、员工数或客户价值。"
        ),
        display="matrix",
    )
    comparison["cohort_key"] = cohort["cohort_key"]
    pair = _size_pair(size_group, group_known_size, size_rest, rest_known_size)
    if pair:
        chosen, group_hits, rest_hits, group_denom, rest_denom = pair
        comparison["brief"] = (
            f"有角色和规模资料的企业中，带“生产型”标签的 {group_denom} 家有 "
            f"{group_hits} 家{chosen}；不带该标签的 {rest_denom} 家有 {rest_hits} 家{chosen}。"
        )
    else:
        comparison["brief"] = (
            "标签“生产型”只说明来源分类，不能说明实际生产；规模档位不够做对照。"
        )
    _attach_ref(comparison, fact_panels, SIZE_PID, "enterpriseSize")
    return cohort, comparison


def _matrix_rows(ctx, evidence, group, rest, field, categories, *, group_label, rest_label):
    rows = []
    for label, ids in ((group_label, group), (rest_label, rest)):
        known = {sid for sid in ids if _profile_value(evidence, evidence.profiles, sid, field)}
        for category in categories:
            members = [
                sid for sid in ids
                if _profile_value(evidence, evidence.profiles, sid, field) == category
            ]
            rows.append(_row(
                ctx, label, members, scope=ids, known=known, column=category,
                note=(
                    f"这一组 {len(known)} 家有规模档位；本格是其中“{category}”的 "
                    f"{len(members)} 家。"
                ),
            ))
    return rows


# ---------------------------------------------------------------- terms


def _term_index(profiles):
    keywords = {}
    complete = set()
    truncated = set()
    empty_complete = set()
    for sid, profile in profiles.items():
        terms = _keyword_list(profile)
        keywords[sid] = set(terms)
        if _tags_complete(profile):
            complete.add(sid)
            if not terms:
                empty_complete.add(sid)
        if profile.get("keywords_truncated") is True:
            truncated.add(sid)
    return keywords, complete, truncated, empty_complete


def _select_terms(profiles, keywords, minimum):
    counts = Counter()
    industries = defaultdict(set)
    for sid, terms in keywords.items():
        for term in terms:
            counts[term] += 1
            value = _text((profiles.get(sid) or {}).get("industry_l1"))
            if value:
                industries[term].add(value)
    candidates = []
    for term, count in counts.items():
        if count < minimum or len(term) < 4:
            continue
        if len(industries[term]) < 2:
            continue
        candidates.append((term, count, len(industries[term])))
    candidates.sort(key=lambda item: (-item[1], -item[2], item[0]))
    selected = []
    for term, _count, _industries in candidates:
        ids = {sid for sid, terms in keywords.items() if term in terms}
        if any(_overlap(ids, existing) > 0.5 for _term, existing in selected):
            continue
        selected.append((term, ids))
        if len(selected) >= 2:
            break
    return selected


def _positive_known(known, positive):
    """K only when there is at least one genuine non-positive observation."""
    known = set(known or ())
    positive = set(positive or ())
    return known if known - positive else None


def _joint_known(left_known, left_positive, right_known, right_positive, joint):
    """A joint K needs explicit non-positives on both sides, not just positives."""
    left_known, right_known = set(left_known or ()), set(right_known or ())
    if not (left_known - set(left_positive or ())):
        return None
    if not (right_known - set(right_positive or ())):
        return None
    return _positive_known(left_known & right_known, joint)


def _overlap(left, right):
    if not left or not right:
        return 0.0
    return len(left & right) / min(len(left), len(right))


def _term_cohorts(ctx, evidence: _Evidence, profiles, fact_panels):
    minimum = max(4, math.ceil(len(profiles) * 0.04))
    keywords, complete, truncated, empty_complete = _term_index(profiles)
    selected = _select_terms(profiles, keywords, minimum)
    cohorts, panels = [], []

    for term, selected_ids in selected:
        evidence_map = {sid: evidence.term_evidence(sid, term) for sid in selected_ids}
        members = {sid for sid in selected_ids if evidence_map.get(sid)}
        rest = complete - selected_ids
        unverified = selected_ids - members
        if len(members) < 4 or len(rest) < 3:
            continue
        size_group = Counter(evidence.size_of(sid) for sid in members if evidence.size_of(sid))
        size_rest = Counter(evidence.size_of(sid) for sid in rest if evidence.size_of(sid))
        group_known_size, rest_known_size = sum(size_group.values()), sum(size_rest.values())
        group_l1 = Counter(evidence.industry_l1(sid) for sid in members if evidence.industry_l1(sid))
        rest_l1 = Counter(evidence.industry_l1(sid) for sid in rest if evidence.industry_l1(sid))
        group_known_l1, rest_known_l1 = sum(group_l1.values()), sum(rest_l1.values())
        if group_known_size < 3 and group_known_l1 < 3:
            continue
        differences = [
            _size_difference(
                size_group, group_known_size, size_rest, rest_known_size,
                rest_label="对照组",
            )
        ]
        modal = _modal_combo(members, lambda sid, field: _profile_value(evidence, profiles, sid, field),
                             ("industry_l1", "size"))
        representative, representative_why = _representative(members, evidence, profiles)
        counterexamples = []
        internal = _internal_counterexample(members, evidence, profiles, modal)
        if internal:
            internal["evidence_ids"] = list(evidence_map.get(internal["subject_id"]) or ())
            counterexamples.append(internal)
        external = _external_counterexample(rest, evidence, profiles, modal)
        if external:
            external["evidence_ids"] = list(evidence.base_evidence(external["subject_id"], "industry.firstIndustry"))
            counterexamples.append(external)

        member_evidence = {sid: list(evidence_map.get(sid) or ()) for sid in sorted(members)}
        source_pairs = []
        for sid in sorted(members):
            for pair in evidence.term_sources(sid, term):
                if pair not in source_pairs:
                    source_pairs.append(pair)
        incomplete_members = sorted(members & truncated)
        unknown_rest = len(profiles) - len(members) - len(rest)
        cohort_key = _stable_key("seg_term_", term)
        source_labels = [
            "企业标签.businessTags" if pid == TAG_PID else "企业产品标签.tagNames"
            for pid, _field in source_pairs
        ]
        source_label_text = "、".join(source_labels) or "企业标签.businessTags"
        description_bits = [
            f"这 {len(members)} 家的业务词里都出现了“{term}”。词表只说明企业这样描述业务范围，"
            "不代表它真的做这项业务、做了多少或卖到哪里。",
        ]
        if incomplete_members:
            description_bits.append(
                f"其中 {len(incomplete_members)} 家词表被截断，只能确认已经看到的这个词，"
                "不能说明没有别的业务。"
            )
        if unknown_rest:
            description_bits.append(
                f"另外 {unknown_rest} 家的词表不全或词没对上记录，没有放进对照，"
                "也不能算“没有这项业务”。"
            )
        description = "".join(description_bits)

        coverage_bits = []
        if incomplete_members:
            coverage_bits.append(
                f"这 {len(members)} 家里 {len(incomplete_members)} 家词表截断；"
            )
        else:
            coverage_bits.append(f"这 {len(members)} 家的词表都能读到；")
        coverage_bits.append(f"词表完整且不含该词的 {len(rest)} 家作为对照；")
        if unknown_rest:
            coverage_bits.append(f"另外 {unknown_rest} 家没有放进对照；")
        if empty_complete & rest:
            coverage_bits.append(f"对照组里有 {len(empty_complete & rest)} 家词表完整但没有词；")
        if unverified:
            coverage_bits.append(f"另有 {len(unverified)} 家已见该词却对不上记录；")
        coverage_bits.append(
            f"规模档位：这组 {group_known_size}/{len(members)} 家有，其余 "
            f"{rest_known_size}/{len(rest)} 家有；行业门类：这组 "
            f"{group_known_l1}/{len(members)} 家有，其余 {rest_known_l1}/{len(rest)} 家有。"
        )
        coverage_note = "".join(coverage_bits)
        cohort = _cohort_payload(
            cohort_key=cohort_key,
            title=f"来源业务词“{term}”的跨行业成员",
            rule=f"{source_label_text} 已观察或已见截断词中包含“{term}”",
            description=description,
            subject_ids=members,
            sources=source_pairs or [(TAG_PID, "businessTags")],
            differences=differences,
            counterexamples=counterexamples,
            questions=[
                f"这 {len(members)} 家里，哪些真的靠“{term}”赚钱，哪些只是经营范围里有这个词？",
                (f"词表被截断的 {len(incomplete_members)} 家还有哪些业务没看到，"
                 "会不会改变这组的边界？"
                 if incomplete_members else
                 "这组的词表都完整，接下来要问的是：这项业务占收入多少？"),
                "和别的群重叠的企业，是同一门生意，还是不同业务线？",
            ],
            coverage_note=coverage_note,
            representative_subject_ids=[representative] if representative else [],
            member_evidence=member_evidence,
            representatives=[{
                "subject_id": representative,
                "enterprise_name": evidence.name(representative),
                "why": representative_why,
                "evidence_ids": list(member_evidence.get(representative) or ()),
            }] if representative else [],
        )
        cohorts.append(cohort)

        categories_size = [label for label in CANONICAL_SIZES if label in size_group or label in size_rest]
        rows = _matrix_rows(
            ctx, evidence, members, rest, "size", categories_size,
            group_label=f"含“{term}”（{len(members)} 家）",
            rest_label=f"词表完整且不含该词（{len(rest)} 家）",
        )
        finding = (
            _size_contrast(
                size_group, group_known_size, size_rest, rest_known_size,
                rest_label="词表完整且不含该词的企业",
            )
            or "这组的规模档位不够做对照，暂时只保留原始计数。"
        )
        comparison = panel(
            f"{cohort_key}_size",
            f"带“{term}”标签的企业：规模对比",
            finding,
            rows=rows,
            sources=[*source_pairs, (SIZE_PID, "enterpriseSize"),
                     (BASE_PID, "industry.firstIndustry")],
            period=_period(ctx),
            limit=(
                f"规模档位：这组 {group_known_size}/{len(members)} 家有，其余 "
                f"{rest_known_size}/{len(rest)} 家有；没有档位的没有补成某一档。"
                + (
                    f"词表被截断的 {len(incomplete_members)} 家不放进对照；"
                    if incomplete_members else ""
                )
                + "完整但空词只说明词表没列这个词，不代表企业没有这项业务。"
                "来源词表不是收入清单。"
            ),
            interpretation=(
                "词频和规模只描述来源标签；同一企业可以有多个业务词，群与群会重叠。"
            ),
            display="matrix",
        )
        comparison["cohort_key"] = cohort_key
        _attach_ref(comparison, fact_panels, SIZE_PID, "enterpriseSize")
        panels.append(comparison)

    return cohorts, panels


# ---------------------------------------------------------------- overlap


def _overlap_panel(ctx, cohorts):
    rows = []
    for cohort in cohorts:
        rows.append(_row(
            ctx,
            (cohort['title'] if cohort['title'].endswith("成员") else f"{cohort['title']}成员"),
            cohort["subject_ids"],
            scope=ctx.ids,
            known=None,
            note=(
                f"这组规则识别出 {len(cohort['subject_ids'])} 家；同一企业可以出现在多个群，"
                "家数不能相加当客户数。"
            ),
        ))
    for index, left in enumerate(cohorts):
        for right in cohorts[index + 1:]:
            left_ids = set(left["subject_ids"])
            right_ids = set(right["subject_ids"])
            common = left_ids & right_ids
            if not common:
                continue
            rows.append(_row(
                ctx,
                f"{left['title']} ∩ {right['title']}",
                common,
                scope=left_ids | right_ids,
                known=None,
                note=(
                    f"两组重叠 {len(common)} 家；分别 {len(left_ids)} 家、{len(right_ids)} 家，"
                    f"去重后 {len(left_ids | right_ids)} 家。重叠的 {len(common)} 家不是额外客户。"
                ),
            ))
    if not cohorts:
        return None
    union = set()
    for cohort in cohorts:
        union |= set(cohort["subject_ids"])
    rows.append(_row(
        ctx,
        "全部核心群去重并集",
        union,
        scope=ctx.ids,
        known=None,
        note=f"去重后 {len(union)} 家；不是各群成员数相加。",
    ))
    total_memberships = sum(len(cohort["subject_ids"]) for cohort in cohorts)
    repeated = total_memberships - len(union)
    finding = (
        f"{len(cohorts)} 个核心群共有 {total_memberships} 条成员关系，去重后是 "
        f"{len(union)} 家企业。"
    )
    if repeated:
        finding += (
            f"相差的 {repeated} 条是同一企业被多个群重复计入的次数，不是 {repeated} 家企业；"
            "各群家数不能相加当客户数。"
        )
    else:
        finding += "这次没有企业同时落在两个群里，各群家数可以直接相加当去重企业数。"
    sources = []
    for cohort in cohorts:
        for source in cohort.get("sources") or ():
            item = (source["product_id"], source["source_field"])
            if item not in sources:
                sources.append(item)
    result = panel(
        "seg_overlap_union",
        "核心群重叠与去重并集",
        finding,
        rows=rows,
        sources=sources or [(TAG_PID, "businessTags")],
        period=_period(ctx),
        limit="并集只覆盖这三条规则碰到的企业；不是客户总量，也不代表其余企业没有这些特征。",
        interpretation="重叠是规则成员关系，不是购买关系或相似度；讨论时按企业去重。",
        display="text",
    )
    return result


# --------------------------------------------------------------- candidates


def _multi_entity_candidate(ctx, evidence: _Evidence, fact_panels):
    investment = set(evidence.investment_pos)
    branch = set(evidence.branch_pos)
    joint = investment & branch
    union = investment | branch
    investment_known = evidence.investment_known
    branch_known = evidence.branch_known
    joint_known = investment_known & branch_known
    union_known = investment_known | branch_known
    investment_scope = evidence.scope(INVESTMENT_PID)
    branch_scope = evidence.scope(BRANCH_PID)
    investment_queried = evidence.queried(INVESTMENT_PID)
    branch_queried = evidence.queried(BRANCH_PID)
    joint_scope = investment_scope & branch_scope
    joint_queried = investment_queried & branch_queried
    any_scope = investment_scope | branch_scope
    if not union:
        return None
    rows = [
        _row(
            ctx, "有对外投资正记录", investment,
            scope=evidence.scope(INVESTMENT_PID),
            known=_positive_known(investment_known, investment),
            note=(
                f"适用 {len(investment_scope)} 家，已查 {len(investment_queried)} 家；"
                f"{len(investment)} 家的投资数量大于 0，"
                f"{len(investment_queried - evidence.investment_known)} 家没有返回数量。"
                f"另有 {len(investment_scope - investment_queried)} 家没有查询；"
                "没有数量或没有查，都不能算“没有投资”。"
            ),
        ),
        _row(
            ctx, "有分支正记录", branch,
            scope=evidence.scope(BRANCH_PID),
            known=_positive_known(branch_known, branch),
            note=(
                f"适用 {len(branch_scope)} 家，已查 {len(branch_queried)} 家；"
                f"{len(branch)} 家的分支数量大于 0，"
                f"{len(branch_queried - evidence.branch_known)} 家没有返回数量。"
                f"另有 {len(branch_scope - branch_queried)} 家没有查询；"
                "没有数量或没有查，都不能算“没有分支”。"
            ),
        ),
        _row(
            ctx, "两项均有正记录（联合候选）", joint,
            scope=joint_scope,
            known=_joint_known(investment_known, investment, branch_known, branch, joint),
            note=(
                f"两项都适用 {len(joint_scope)} 家、都查过 {len(joint_queried)} 家；"
                f"两项数量都大于 0 的 {len(joint)} 家，其余 "
                f"{len(joint_scope) - len(joint)} 家里，"
                f"{len(joint_scope - joint_known)} 家至少一项没有数量，"
                f"{len(joint_known - joint)} 家两项都有数值但至少一项为 0。"
                "没有数量的不能算“没有”；明确为 0 的那一项就是 0。"
                "两项都有只算两项数量都大于 0 的企业，这个家数也不是投资笔数或分支数。"
            ),
        ),
        _row(
            ctx, "任一有正记录（去重并集）", union,
            scope=any_scope,
            known=_joint_known(investment_known, investment, branch_known, branch, union),
            note=(
                f"任一项适用 {len(any_scope)} 家，观察到正记录的并集 {len(union)} 家，"
                f"不是 {len(investment)}+{len(branch)} 相加；"
                f"其余 {len(any_scope) - len(union)} 家里，"
                f"{len(any_scope - union_known)} 家至少一项没有数量，"
                f"{len(union_known - union)} 家两项都有数值但都是 0。"
            ),
        ),
    ]
    rows = [row for row in rows if row is not None]
    if not rows:
        return None
    if joint:
        finding = (
            f"有分支和投资记录的企业有 {len(joint)} 家，可以先做收款/对账访谈；"
            "目前没有账户或资金归属资料，不能按资金潜力分组。"
        )
    else:
        finding = (
            "这次没有同时有分支和投资记录的企业，暂时没有联合访谈对象；"
            "可以从有分支或有投资的企业问起：收款、开票、对账分别由谁做。"
        )
    result = panel(
        "seg_multi_entity_candidate",
        "多主体组织网络：访谈线索，不是客群",
        finding,
        rows=rows,
        sources=[(INVESTMENT_PID, "total"), (BRANCH_PID, "total")],
        period=f"累计记录，资料截至 {_as_of(ctx)}",
        limit=(
            "至少一项没有数量的企业，不能算“没有”，也不能当对照；明确为 0 的那一项就是 0。"
            "投资不等于控股，分支不等于统一收款或资金归集。"
        ),
        interpretation=(
            "有联合记录的企业先用来做收款/对账访谈；"
            if joint else "没有联合记录时，可以分别从有投资或有分支的企业问起；"
        ) + "不发布为典型群、优质客户或存款潜力排序。",
        display="text",
    )
    _attach_ref(result, fact_panels, BRANCH_PID, "total")
    return result


def _small_sample_panel(ctx, evidence: _Evidence, fact_panels):
    promotion = set(evidence.promotion_pos)
    website = set(evidence.website_true)
    joint = promotion & website
    joint_scope = evidence.scope(PROMOTION_PID) & evidence.scope(WEBSITE_PID)
    if not promotion and not website:
        return None
    rows = [
        _row(
            ctx, "有推广链接正记录", promotion,
            scope=evidence.scope(PROMOTION_PID),
            known=_positive_known(evidence.promotion_known, promotion),
            note=(
                f"{len(ctx.ids) - len(evidence.promotion_known)} 家没有返回数值或没有记录，"
                "不能当成不推广。"
            ),
        ),
        _row(
            ctx, "官网明确列方案/案例/招商至少一项", website,
            scope=evidence.scope(WEBSITE_PID),
            known=evidence.website_known,
            note=(
                f"只有 {len(evidence.website_known)} 家的模块字段有明确 true/false；"
                "其余企业没有这些字段，不能补成“没有”。"
            ),
        ),
        _row(
            ctx, "两项同时出现", joint,
            scope=joint_scope,
            known=_joint_known(
                evidence.promotion_known, promotion, evidence.website_known, website, joint
            ),
            note=(
                f"两项都适用 {len(joint_scope)} 家，两项同时出现的 {len(joint)} 家；"
                "不能据此叫线上获客型或数字化成熟群。"
            ),
        ),
    ]
    finding = (
        f"两项同时出现的只有 {len(joint)} 家，先保留个案，不单独设群；"
        "也不能说明线上获客、推广预算、数字化成熟度或资金活跃。"
    )
    rows = [row for row in rows if row is not None]
    result = panel(
        "seg_small_sample_online",
        "线上推广小样本观察：不构成客群",
        finding,
        rows=rows,
        sources=[(PROMOTION_PID, "prmtLinksNumber"),
                 (WEBSITE_PID, "domainSolution"),
                 (WEBSITE_PID, "domainCustomerCase"),
                 (WEBSITE_PID, "domainMerchant")],
        period=f"资料快照，截至 {_as_of(ctx)}",
        limit="没有返回或字段没覆盖，都不等于“没有”；两项记录也不是同一时点。",
        interpretation="只当线索；不进入核心客群，也不改变客户价值判断。",
        display="text",
    )
    _attach_ref(result, fact_panels, PROMOTION_PID, "prmtLinksNumber")
    return result


def _boundary_panel(ctx, evidence: _Evidence, profiles):
    keywords, complete, truncated, empty_complete = _term_index(profiles)
    role_unknown = set(profiles) - {
        sid for sid, profile in profiles.items()
        if _tokens(profile.get("enterprise_classification"))
    }
    investment_scope = evidence.scope(INVESTMENT_PID)
    branch_scope = evidence.scope(BRANCH_PID)
    investment_unknown = investment_scope - evidence.investment_known
    branch_unknown = branch_scope - evidence.branch_known
    investment_unqueried = investment_scope - evidence.queried(INVESTMENT_PID)
    branch_unqueried = branch_scope - evidence.queried(BRANCH_PID)
    rows = [
        _row(
            ctx, "业务词表被截断", truncated,
            scope=ctx.ids, known=None,
            note=(
                "只能确认已经看到的词存在，不能根据没看到的词排除这项业务；"
                "这次没有把截断词表当完整词表。"
            ),
        ),
        _row(
            ctx, "业务词表完整但没有词", empty_complete,
            scope=ctx.ids, known=None,
            note="来源词表完整且没有列出业务词；仍不等于企业没有其他未收录业务。",
        ),
        _row(
            ctx, "来源角色没有返回", role_unknown,
            scope=ctx.ids, known=None,
            note="不能当成只销售、非生产或不属于“生产型”。",
        ),
    ]
    if investment_scope:
        rows.append(_row(
            ctx, "对外投资没有数值（已查范围）", investment_unknown,
            scope=investment_scope, known=None,
            note=(
                f"不能当成没有投资；另有 {len(investment_unqueried)} 家没有查询。"
                "投资数量是累计记录，不是本期新增。"
            ),
        ))
    if investment_unqueried:
        rows.append(_row(
            ctx, "对外投资没有查询", investment_unqueried,
            scope=investment_scope, known=None,
            note=(
                f"适用但没有查询 {len(investment_unqueried)} 家；不等于没有投资，"
                "也不和已查范围的缺失混在一起。"
            ),
        ))
    if branch_scope:
        rows.append(_row(
            ctx, "分支没有数值（已查范围）", branch_unknown,
            scope=branch_scope, known=None,
            note=(
                f"不能当成没有分支；另有 {len(branch_unqueried)} 家没有查询。"
                "分支记录不是控股或统一经营证据。"
            ),
        ))
    if branch_unqueried:
        rows.append(_row(
            ctx, "分支没有查询", branch_unqueried,
            scope=branch_scope, known=None,
            note=(
                f"适用但没有查询 {len(branch_unqueried)} 家；不等于没有分支，"
                "也不和已查范围的缺失混在一起。"
            ),
        ))
    rows = [row for row in rows if row is not None]
    if not rows:
        return None
    finding = (
        f"{len(truncated)} 家词表被截断、{len(empty_complete)} 家词表完整但没有词；"
        f"{len(role_unknown)} 家没有返回企业角色标签；"
        f"已查企业中，投资和分支没有数值的分别 {len(investment_unknown)} 家、"
        f"{len(branch_unknown)} 家；没有查询的分别 {len(investment_unqueried)} 家、"
        f"{len(branch_unqueried)} 家。"
        "这些都不等于“没有”，也不进对照的分母。"
    )
    result = panel(
        "seg_boundary_unknowns",
        "比较边界：没返回、词表截断和空词都不等于“没有”",
        finding,
        rows=rows,
        sources=[(TAG_PID, "businessTags"), (TAG_PID, "enterpriseClassification"),
                 (INVESTMENT_PID, "total"), (BRANCH_PID, "total")],
        period=f"资料快照，截至 {_as_of(ctx)}",
        limit="每行是各自字段的缺失家数，不是共同样本；不同产品的缺失不能互相替代。",
        interpretation="这张表用来防止把没查、没返回或截断误写成“没有”；不影响已经观察到的成员家数。",
        display="text",
    )
    return result


def _no_core_panel(ctx, evidence: _Evidence, profiles):
    if not profiles:
        return None
    industry_known = {sid for sid in ctx.ids if evidence.industry_l2(sid)}
    size_known = {sid for sid in ctx.ids if evidence.size_of(sid)}
    keyword_known = {sid for sid in ctx.ids if _keyword_list(profiles.get(sid) or {})}
    rows = [
        _row(ctx, "登记行业有记录", industry_known, scope=ctx.ids, known=industry_known,
             note="只说明基础字段有记录，不是客群结论。"),
        _row(ctx, "规模四档有记录", size_known, scope=ctx.ids, known=size_known,
             note="只说明规模档位有记录，不是客群结论。"),
        _row(ctx, "业务词有记录", keyword_known, scope=ctx.ids, known=keyword_known,
             note="只说明来源词表非空，不是客群结论。"),
    ]
    rows = [row for row in rows if row is not None]
    if not rows:
        return None
    finding = (
        "这次没有找到同时满足三个条件的核心客群：定义字段能重建、两边各有至少 3 家"
        "能对上非定义特征、还能给出真实代表和边界。"
        "所以本章不发布空壳客群，只保留候选和边界事实，等补证后再分组。"
    )
    return panel(
        "seg_no_core",
        "当前没有可发布的核心客群",
        finding,
        rows=rows,
        sources=[(BASE_PID, "industry.secondIndustry"),
                 (SIZE_PID, "enterpriseSize"), (TAG_PID, "businessTags")],
        period=_period(ctx),
        limit="字段有记录不等于差异成立；没有两边的对照时，不用行业或规模排行代替客群。",
        interpretation="先不发布空壳群；补上可比的字段后再评估。",
        display="text",
    )


# ---------------------------------------------------------------- chapter 7


def _detect_variant(ctx):
    text = _text(getattr(ctx, "business", ""))
    lowered = text.lower()
    scored = []
    for order, (key, label, words) in enumerate(_BUSINESS_VARIANTS):
        score = 0
        matches = []
        for word in words:
            if word.lower() in lowered:
                score += max(1, len(word))
                matches.append(word)
        if score:
            scored.append((score, -order, key, label, matches))
    if not scored:
        return None
    scored.sort(reverse=True)
    _score, _order, key, label, matches = scored[0]
    alternatives = [item[3] for item in scored[1:]]
    return key, label, matches, alternatives


def _cohort_decision_panel(ctx, cohorts):
    if not cohorts:
        return None
    rows = []
    for cohort in cohorts:
        rows.append(_row(
            ctx,
            f"核心群：{cohort['title']}",
            cohort["subject_ids"],
            scope=ctx.ids,
            known=None,
            note=(
                f"识别规则：{cohort['rule']}。先问这 {len(cohort['subject_ids'])} 家里"
                "哪些真的符合这句话；如果只是来源标签或经营范围词，就不要按群名直接套材料，"
                "按实际业务重新分组。"
            ),
        ))
    rows = [row for row in rows if row is not None]
    if not rows:
        return None
    sources = []
    for cohort in cohorts:
        for source in cohort.get("sources") or ():
            item = (source["product_id"], source["source_field"])
            if item not in sources:
                sources.append(item)
    return panel(
        "app_cohort_decisions",
        "核心群：先核实群名，再决定怎么用",
        (
            f"这 {len(cohorts)} 组都只是名单里的识别规则，不是需求群。"
            "先各约一次短访，确认群名背后的实际业务；如果对不上，就按实际业务重新分组，"
            "不按群名套材料。"
        ),
        rows=rows,
        sources=sources or [(TAG_PID, "businessTags")],
        period=_period(ctx),
        limit="群成员数不是业务规模；群定义也不能替代实际采购、账户或成交事实。",
        interpretation="各组可以分别约访，但不要把一个群的结论直接搬到另一个群。",
        display="text",
    )


def _application_panels(ctx, evidence: _Evidence, cohorts, fact_panels):
    variant = _detect_variant(ctx)
    if variant is None:
        panels = [_generic_application(ctx, cohorts, fact_panels)]
    else:
        key, _label, _matches, alternatives = variant
        builder = {
            "deposit": _application_deposit,
            "industrial": _application_industrial,
            "software": _application_software,
            "marketing": _application_marketing,
            "crossborder": _application_crossborder,
            "workforce": _application_workforce,
        }[key]
        result = builder(ctx, evidence, cohorts, fact_panels)
        if result is None:
            result = _generic_application(ctx, cohorts, fact_panels)
        if alternatives:
            result["limit"] = (
                f"{result.get('limit', '')} 业务描述里还出现了“{('、'.join(alternatives))}”等词；"
                "因为这份名单没有客户和业务线的对应关系，这次没有分开统计。"
            ).strip()
        panels = [result]
    decision = _cohort_decision_panel(ctx, cohorts)
    if decision is not None:
        panels.append(decision)
    return panels


def _application_panel(ctx, key, title, finding, rows, sources, *, limit, interpretation, ref=None):
    clean_rows = [row for row in rows if row is not None]
    if not clean_rows:
        return None
    result = panel(
        f"app_{key}",
        title,
        finding,
        rows=clean_rows,
        sources=sources,
        period=_period(ctx),
        limit=limit,
        interpretation=interpretation,
        display="text",
    )
    if ref:
        result["ref"] = ref
    return result


def _panel_row(fact_panels, panel_key, label):
    for item in fact_panels or ():
        if not isinstance(item, dict) or _text(item.get("key")) != panel_key:
            continue
        for row in item.get("rows") or ():
            if isinstance(row, dict) and _text(row.get("label")) == label:
                return row
    return None


def _application_deposit(ctx, evidence, cohorts, fact_panels):
    investment = set(evidence.investment_pos)
    branch = set(evidence.branch_pos)
    joint = investment & branch
    joint_scope = evidence.scope(INVESTMENT_PID) & evidence.scope(BRANCH_PID)
    joint_row = _panel_row(fact_panels, "org-network", "两项均有记录")
    cross_row = _panel_row(fact_panels, "geo-cross-city", "已收录分支地点见异地")
    joint_ids = set(joint_row.get("subject_ids") or ()) if joint_row else set()
    cross_ids = set(cross_row.get("subject_ids") or ()) if cross_row else set()
    cross_joint = joint_ids & cross_ids if joint_row and cross_row else set()
    rows = []
    if joint or evidence.investment_known or evidence.branch_known:
        rows.append(_row(
            ctx, "多主体组织候选：投资与分支均有正记录", joint,
            scope=joint_scope,
            known=_joint_known(
                evidence.investment_known, investment,
                evidence.branch_known, branch, joint,
            ),
            note=(
                f"两项组织记录都有的 {len(joint)} 家，作为收款/对账访谈候选。"
                "至少一项没有数量的不能算“没有”；明确为 0 的那一项就是 0。"
            ),
        ))
    if cross_joint:
        rows.append(_row(
            ctx, "两项组织记录都有，且分支见异地", cross_joint,
            scope=joint_ids, known=None,
            note=(
                f"这 {len(joint_ids)} 家两项组织记录都有；其中 {len(cross_joint)} 家"
                "已收录分支地址出现在注册地之外的城市。没有见到异地分支的，"
                "只能说明已收录地址里没有，不能说明没有异地经营。"
            ),
        ))
    if evidence.promotion_pos:
        rows.append(_row(
            ctx, "有推广链接正记录", evidence.promotion_pos,
            scope=evidence.scope(PROMOTION_PID),
            known=_positive_known(evidence.promotion_known, evidence.promotion_pos),
            note=(
                "推广记录和收款、对账没有直接关系，不作为谈集中结算的理由；"
                "它也不是广告费、效果或获客预算。"
            ),
        ))
    if evidence.website_true:
        rows.append(_row(
            ctx, "官网明确列方案/案例/招商至少一项", evidence.website_true,
            scope=evidence.scope(WEBSITE_PID), known=evidence.website_known,
            note=(
                "官网展示和收款、对账没有直接关系；只有模块字段有明确 true/false 的企业"
                "在分母里，其余没有字段，不能补成“没有”。"
            ),
        ))
    if evidence.workforce_known:
        rows.append(_row(
            ctx, _workforce_label(evidence), evidence.workforce_known,
            scope=evidence.scope(WORKFORCE_PID), known=evidence.workforce_known,
            note=(
                f"含 {len(evidence.workforce_known - evidence.workforce_pos)} 家明确为零；"
                "单险种参保人数不是员工总数，也不能说明存款余额或资金归集。"
            ),
        ))
    if evidence.projects_known:
        rows.append(_row(
            ctx, "有公开招投标角色记录", evidence.projects_known,
            scope=evidence.scope(PROJECTS_PID),
            known=_positive_known(evidence.projects_known, evidence.projects_pos),
            note="只查了少量企业；公告不等于成交或回款，也不能说明收款主体。",
        ))
    sources = [
        (INVESTMENT_PID, "total"), (BRANCH_PID, "total"),
        (PROMOTION_PID, "prmtLinksNumber"),
        (WEBSITE_PID, "domainSolution"), (WEBSITE_PID, "domainCustomerCase"),
        (WEBSITE_PID, "domainMerchant"),
        (WORKFORCE_PID, "oldAgeInsuranceNum"), (WORKFORCE_PID, "year"),
        (PROJECTS_PID, "resultList.role"),
    ]
    if cross_joint:
        sources.extend([
            (BRANCH_PID, "resultList.addressValue"),
            (BASE_PID, "addressValue.city"),
        ])
    if joint:
        cross_claim = (
            f"，其中至少 {len(cross_joint)} 家有注册城市以外的分支记录"
            if cross_joint else ""
        )
        finding = (
            f"{len(joint)} 家同时有分支和对外投资记录{cross_claim}。"
            "先问财务各地由谁收款、开票、对账；若各主体独立收款，就改问各自的对账难点。"
        )
    else:
        finding = (
            "这次没有同时出现对外投资和分支正记录的企业，暂时没有多主体收款访谈对象。"
            "可以从有分支或有投资记录的企业问起：收款、开票、对账分别由谁做。"
        )
    return _application_panel(
        ctx, "deposit",
        "对公存款与结算：先问各地由谁收款、开票、对账",
        finding,
        rows,
        sources,
        limit="没有账户和余额资料，不能判断哪家存款潜力更大。",
        interpretation=(
            "要比较存款潜力，需用同一期间的授权日均余额、余额稳定性与账户归属，"
            "并选可比客户作对照。分支、投资和推广记录不能代替这些资料。"
        ),
        ref=_ref_for(fact_panels, BRANCH_PID, "total") or _ref_for(fact_panels, INVESTMENT_PID, "total"),
    )


def _application_industrial(ctx, evidence, cohorts, fact_panels):
    role = next((item for item in cohorts if item.get("cohort_key") == "seg_role_production"), None)
    rows = []
    if role:
        rows.append(_row(
            ctx, "来源角色含生产型的成员", role["subject_ids"],
            scope=ctx.ids, known=None,
            note="标签里写“生产型”不等于自己生产；只用来挑工序访谈对象。",
        ))
    if evidence.factory_known:
        rows.append(_row(
            ctx, "有工厂档案记录", evidence.factory_known,
            scope=evidence.scope(FACTORY_PID),
            known=_positive_known(evidence.factory_known, evidence.factory_pos),
            note="有档案不等于满产；厂房和月产值单位不明时不做体量排名。",
        ))
    if evidence.patents_pos:
        rows.append(_row(
            ctx, "有专利类型记录", evidence.patents_pos,
            scope=evidence.scope(PATENT_PID),
            known=_positive_known(evidence.patents_known, evidence.patents_pos),
            note="专利数量不是研发实力，也不代表工序或设备需求。",
        ))
    if evidence.projects_known:
        rows.append(_row(
            ctx, "有公开招投标角色记录", evidence.projects_known,
            scope=evidence.scope(PROJECTS_PID),
            known=_positive_known(evidence.projects_known, evidence.projects_pos),
            note="公告不等于采购成交，不能据此判断设备预算。",
        ))
    if not rows:
        return None
    factory_note = (
        f"名单里工厂或工艺字段有记录的有 {len(evidence.factory_known)} 家。"
        if evidence.factory_known
        else "这批名单没有工厂、工艺或设备记录，暂时判断不了谁自己生产、谁外协。"
    )
    finding = (
        f"{factory_note} 专利记录 {len(evidence.patents_pos)} 家，公开招投标记录 "
        f"{len(evidence.projects_known)} 家。先找生产负责人问：这道工序是自己做、外协做，"
        "还是上游做完再交付；检验由谁负责。如果企业不执行这道工序，就不要拿同款设备或"
        "产线案例去套，改问它实际卡在哪一步。"
    )
    sources = [(TAG_PID, "enterpriseClassification"), (PATENT_PID, "patentTypeStat"),
               (PROJECTS_PID, "resultList.role")]
    if evidence.factory_known:
        sources.extend([(FACTORY_PID, "factoryTypeList"), (FACTORY_PID, "companyTechnicList")])
    return _application_panel(
        ctx, "industrial",
        "工业设备与生产服务：先问这道工序由谁做",
        finding,
        rows,
        sources,
        limit=(
            "工艺相近不等于需要同款设备；设备利用率、瓶颈、预算和采购时间都还没有资料。"
            "工厂档案只说明有记录，不代表产能或采购意图。"
        ),
        interpretation=(
            "先核实工序执行方和检验责任，再决定用哪套案例；不要把行业标签当成生产环节。"
        ),
        ref=_ref_for(fact_panels, FACTORY_PID) or _ref_for(fact_panels, PATENT_PID),
    )


def _it_members(ctx, profiles):
    members = set()
    for sid, profile in profiles.items():
        industry = _text(profile.get("industry_l2"))
        if industry in ("软件和信息技术服务业", "互联网和相关服务"):
            members.add(sid)
            continue
        for term in _keyword_list(profile):
            if any(token in term for token in ("软件", "信息技术", "信息系统", "互联网", "系统集成")):
                members.add(sid)
                break
    return members


def _application_software(ctx, evidence, cohorts, fact_panels):
    members = _it_members(ctx, _profiles(ctx))
    if not members and not evidence.website_true and not evidence.patents_pos:
        return None
    rows = []
    if members:
        rows.append(_row(
            ctx, "业务词或登记行业涉及软件/信息技术", members,
            scope=ctx.ids, known=None,
            note="来源词和登记行业是线索，不说明内部部署 ERP/CRM，也不说明对外软件收入。",
        ))
    if evidence.website_true:
        rows.append(_row(
            ctx, "官网明确列方案/案例/招商至少一项", evidence.website_true,
            scope=evidence.scope(WEBSITE_PID), known=evidence.website_known,
            note="官网模块是公开展示，不是内部系统或客户使用证据。",
        ))
    if evidence.patents_pos:
        rows.append(_row(
            ctx, "有专利类型记录", evidence.patents_pos,
            scope=evidence.scope(PATENT_PID),
            known=_positive_known(evidence.patents_known, evidence.patents_pos),
            note="专利不是软件著作权，也不证明已对外销售软件。",
        ))
    if not rows:
        return None
    finding = (
        f"名单里 {len(members)} 家的业务词或登记行业涉及软件/信息技术，"
        f"{len(evidence.website_true)} 家官网明确列方案/案例/招商，"
        f"{len(evidence.patents_pos)} 家有专利记录。先找信息化或业务负责人问："
        "多地点审批和交付的交接点在哪里，是内部协同还是对外产品。"
        "如果交接只在单一地点发生，就不要讲多地协同，改问单点流程的麻烦。"
    )
    return _application_panel(
        ctx, "software",
        "软件与数字化服务：先分清对外展示和内部流程",
        finding,
        rows,
        [(BASE_PID, "industry.secondIndustry"), (TAG_PID, "businessTags"),
         (WEBSITE_PID, "domainSolution"), (WEBSITE_PID, "domainCustomerCase"),
         (PATENT_PID, "patentTypeStat")],
        limit=(
            "官网、专利或软件业务词都不能说明内部 ERP/CRM 的使用、集成限制或替换意愿；"
            "多地点协同和对外平台流程需要访谈或授权记录。"
        ),
        interpretation=(
            "先分清对外展示和内部流程，再决定演示哪类材料；不把公开展示当作已购买或已部署。"
        ),
        ref=_ref_for(fact_panels, WEBSITE_PID) or _ref_for(fact_panels, BASE_PID),
    )


def _marketing_members(ctx, profiles):
    members = set()
    for sid, profile in profiles.items():
        for term in _keyword_list(profile):
            if any(token in term for token in ("营销", "广告", "品牌", "传播", "推广")):
                members.add(sid)
                break
    return members


def _application_marketing(ctx, evidence, cohorts, fact_panels):
    members = _marketing_members(ctx, _profiles(ctx))
    if not members and not evidence.promotion_pos and not evidence.website_true:
        return None
    rows = []
    if members:
        rows.append(_row(
            ctx, "业务词涉及营销/广告/品牌", members,
            scope=ctx.ids, known=None,
            note="来源词只说明业务范围，不是已有客户案例或投放预算。",
        ))
    if evidence.promotion_pos:
        rows.append(_row(
            ctx, "有推广链接正记录", evidence.promotion_pos,
            scope=evidence.scope(PROMOTION_PID),
            known=_positive_known(evidence.promotion_known, evidence.promotion_pos),
            note="推广链接数不是广告费、流量、转化或下一期预算。",
        ))
    if evidence.website_true:
        rows.append(_row(
            ctx, "官网明确列方案/案例/招商至少一项", evidence.website_true,
            scope=evidence.scope(WEBSITE_PID), known=evidence.website_known,
            note="模块标记是公开展示，不是获客效果或客户采购决策。",
        ))
    if evidence.channel_known:
        rows.append(_row(
            ctx, "有渠道类型记录", evidence.channel_known,
            scope=evidence.scope(CHANNEL_PID),
            known=_positive_known(evidence.channel_known, evidence.channel_pos),
            note="渠道档案所列模式不是订单，也不代表直客/渠道收入占比。",
        ))
    if not rows:
        return None
    finding = (
        f"名单里 {len(members)} 家的业务词涉及营销/广告/品牌，"
        f"{len(evidence.promotion_pos)} 家有推广链接，{len(evidence.website_true)} 家官网有"
        f"方案/案例/招商，{len(evidence.channel_known)} 家有渠道类型记录。"
        "先找市场负责人问：业务以直客还是渠道为主，内容由谁制作，哪类案例可以对外用。"
        "如果以渠道为主，产品案例和渠道招募材料要分开；推广链接不能当广告费或获客效果。"
    )
    return _application_panel(
        ctx, "marketing",
        "营销与品牌服务：先分清直客内容和渠道招募",
        finding,
        rows,
        [(TAG_PID, "businessTags"), (PROMOTION_PID, "prmtLinksNumber"),
         (WEBSITE_PID, "domainSolution"), (WEBSITE_PID, "domainCustomerCase"),
         (WEBSITE_PID, "domainMerchant"), (CHANNEL_PID, "channelTypeList")],
        limit=(
            "客户对外推广的渠道，不等于接触其采购决策人的最佳渠道；花费、效果、预算和"
            "代理关系都要另行核实。"
        ),
        interpretation=(
            "两种材料先拿去访谈；不据推广条数判断营销成熟度或采购意愿。"
        ),
        ref=_ref_for(fact_panels, PROMOTION_PID, "prmtLinksNumber"),
    )


def _ie_members(ctx, profiles):
    members = set()
    for sid, profile in profiles.items():
        for term in _keyword_list(profile):
            if "进出口" in term or term in ("外贸", "出口", "进口", "跨境"):
                members.add(sid)
                break
    return members


def _application_crossborder(ctx, evidence, cohorts, fact_panels):
    members = _ie_members(ctx, _profiles(ctx))
    rows = []
    if members:
        rows.append(_row(
            ctx, "业务词涉及进出口/外贸", members,
            scope=ctx.ids, known=None,
            note="来源业务词不是海关备案、出口订单或目的国实绩。",
        ))
    if evidence.trade_known:
        rows.append(_row(
            ctx, "有外贸明细记录", evidence.trade_known,
            scope=evidence.scope(TRADE_PID),
            known=_positive_known(evidence.trade_known, evidence.trade_pos),
            note="明细日期、货品、买方与目的国可联查；明细没有金额时不计算出口额。",
        ))
    english = _english_site_ids(ctx, evidence)
    if english:
        rows.append(_row(
            ctx, "官网英文版标记为真", english,
            scope=evidence.scope(WEBSITE_PID), known=evidence.website_known,
            note="英文站不是出口订单、目的国或海外主体证据。",
        ))
    if evidence.channel_known:
        rows.append(_row(
            ctx, "有渠道类型记录", evidence.channel_known,
            scope=evidence.scope(CHANNEL_PID),
            known=_positive_known(evidence.channel_known, evidence.channel_pos),
            note="渠道档案所列市场不是订单实绩，也不代表当前仍在经营。",
        ))
    if not rows:
        return None
    trade_scope = evidence.scope(TRADE_PID)
    trade_queried = evidence.queried(TRADE_PID)
    if trade_scope and trade_queried:
        trade_text = f"外贸明细有记录 {len(evidence.trade_known)} 家"
    elif trade_scope:
        trade_text = "外贸明细已授权但这次没有查"
    else:
        trade_text = "这次没有外贸明细记录"
    finding = (
        f"名单里 {len(members)} 家的业务词涉及进出口/外贸；{trade_text}，"
        f"英文官网标记 {len(english)} 家，渠道类型记录 {len(evidence.channel_known)} 家。"
        "先找外贸或关务负责人问：是自营出口还是经代理，谁负责清关和结算，"
        "哪些市场还在发货。如果是代理出口或没有历史记录，就不要讲直客跨境或目的国案例。"
    )
    return _application_panel(
        ctx, "crossborder",
        "跨境物流与外贸服务：先核对外贸身份和历史市场",
        finding,
        rows,
        [(TAG_PID, "businessTags"), (TRADE_PID, "resultList.tradeTime"),
         (WEBSITE_PID, "domainEnglishVersion"), (CHANNEL_PID, "channelTypeList")],
        limit=(
            "海关备案、英文站和进出口业务词都不是已发货记录；未来发货计划、运输偏好和"
            "银行结算路径不能靠外部资料推断。"
        ),
        interpretation=(
            "案例只给已有相近货品或市场记录的企业；没有记录不等于没有出口。"
        ),
        ref=_ref_for(fact_panels, TRADE_PID) or _ref_for(fact_panels, CHANNEL_PID),
    )


def _english_site_ids(ctx, evidence):
    found = []
    for row_map in (evidence._rows(WEBSITE_PID, "domainEnglishVersion"),):
        for sid, rows in row_map.items():
            if sid not in ctx.ids:
                continue
            for row in rows or ():
                if row.get("status") == "observed" and _boolean(row.get("raw_value")) is True:
                    found.append(sid)
                    break
    return set(found)


def _application_workforce(ctx, evidence, cohorts, fact_panels):
    rows = []
    if evidence.workforce_known:
        rows.append(_row(
            ctx, _workforce_label(evidence), evidence.workforce_known,
            scope=evidence.scope(WORKFORCE_PID), known=evidence.workforce_known,
            note="单险种参保人数不是员工总数，也不是净增员或外包需求。",
        ))
    if evidence.recruiting_known:
        rows.append(_row(
            ctx, "有招聘记录", evidence.recruiting_known,
            scope=evidence.scope(RECRUITING_PID),
            known=_positive_known(evidence.recruiting_known, evidence.recruiting_pos),
            note="岗位条数不是在岗人数；同一岗位转载需先去重。",
        ))
    if evidence.branch_pos:
        rows.append(_row(
            ctx, "有分支正记录", evidence.branch_pos,
            scope=evidence.scope(BRANCH_PID),
            known=_positive_known(evidence.branch_known, evidence.branch_pos),
            note="分支存在不等于有实际用工或由同一主体发薪。",
        ))
    if not rows:
        return None
    finding = (
        f"名单里 {_workforce_year_text(evidence)}养老参保人数有记录的有 "
        f"{len(evidence.workforce_known)} 家（其中 "
        f"{len(evidence.workforce_known - evidence.workforce_pos)} 家明确为 0），"
        f"招聘记录 {len(evidence.recruiting_known)} 家，分支正记录 {len(evidence.branch_pos)} 家。"
        "先找人力负责人问：岗位属于哪个主体、在哪里用工、由谁发薪。"
        "如果各地独立招聘、独立发薪，就不要谈集中用工，改问单地招聘和用工管理的麻烦。"
    )
    return _application_panel(
        ctx, "workforce",
        "用工与人力服务：先问岗位属于谁、在哪里用工",
        finding,
        rows,
        [(WORKFORCE_PID, "oldAgeInsuranceNum"), (WORKFORCE_PID, "year"),
         (RECRUITING_PID, "resultList.recruitingName"),
         (RECRUITING_PID, "resultList.recruitingCity"), (BRANCH_PID, "total")],
        limit=(
            "招聘条数不是在岗人数或外包需求；成本、劳动关系和实际用工方式需要授权数据或访谈。"
            "单险种参保人数不是员工总数。"
        ),
        interpretation=(
            "提纲只用来核实主体和用工地；不据记录推断人力成本或服务采购。"
        ),
        ref=_ref_for(fact_panels, WORKFORCE_PID) or _ref_for(fact_panels, RECRUITING_PID),
    )


def _generic_application(ctx, cohorts, fact_panels):
    profiles = _profiles(ctx)
    rows = []
    for cohort in cohorts:
        rows.append(_row(
            ctx, f"公共事实：{cohort['title']}", cohort["subject_ids"],
            scope=ctx.ids, known=None,
            note="只描述已经看到的成员；业务还没说明，不作需求或价值解释。",
        ))
    if not rows:
        for label, value_getter in (
            ("登记行业有记录", lambda sid: _text((profiles.get(sid) or {}).get("industry_l2"))),
            ("规模四档有记录", lambda sid: _text((profiles.get(sid) or {}).get("size")) if _text((profiles.get(sid) or {}).get("size")) in CANONICAL_SIZES else ""),
            ("业务词有记录", lambda sid: "yes" if _keyword_list(profiles.get(sid) or {}) else ""),
        ):
            known = {sid for sid in ctx.ids if value_getter(sid)}
            rows.append(_row(
                ctx, label, known, scope=ctx.ids, known=known,
                note="只说明公共字段有记录，不是业务分群。",
            ))
    finding = (
        "业务还没有说明，这次先不写需求、预算或价值判断，只交公共事实。"
        "补上四件事后再进第 7 章：具体产品/服务与业务线；名单和用户的关系；"
        "想支持的经营决策；可选的内部结果标签及期间。"
    )
    sources = [(TAG_PID, "businessTags"), (BASE_PID, "industry.secondIndustry"),
               (SIZE_PID, "enterpriseSize")]
    for cohort in cohorts:
        for source in cohort.get("sources") or ():
            item = (source["product_id"], source["source_field"])
            if item not in sources:
                sources.append(item)
    return _application_panel(
        ctx, "unspecified",
        "业务尚未说明：先保留公共事实",
        finding,
        rows,
        sources,
        limit="没有业务和名单关系，不能把行业、规模或组织记录翻译成需求或营销建议。",
        interpretation="这不是业务结论；补充业务说明后再建立应用假设和访谈问题。",
        ref=_ref_for(fact_panels, BASE_PID) or _ref_for(fact_panels, TAG_PID),
    )


# ----------------------------------------------------------- optional results


VALIDATED_STATUS = "通过验证"


def validated_result_panels(ctx):
    """Optional addendum from genuinely validated supervised models.

    Only the frozen model ledger is read: no CRM values are copied into a new
    wire form and no per-subject score is emitted.  A panel appears only when
    the confirmed scope declares an authorised target, the model status is the
    validated supervised status, the same definition/unit is present, the
    held-out result beats the simple baseline, and the split/leakage record
    shows a point-in-time or group-disjoint evaluation.
    """
    report = getattr(ctx, "report", None)
    if not isinstance(report, dict):
        return []
    core = report.get("core_analysis")
    if not isinstance(core, dict):
        return []
    models = core.get("models")
    if not isinstance(models, (list, tuple)) or not models:
        return []
    confirmed = core.get("confirmed_scope")
    confirmed = confirmed if isinstance(confirmed, dict) else {}
    settings = confirmed.get("models")
    settings = settings if isinstance(settings, dict) else {}
    task = _text(settings.get("task"))
    if task not in ("classify", "regress"):
        return []
    target_settings = settings.get("target")
    target_settings = target_settings if isinstance(target_settings, dict) else {}
    if target_settings.get("authorized") is not True:
        return []
    definition = _text(target_settings.get("definition"))
    unit = _text(target_settings.get("unit"))
    time_spec = target_settings.get("time")
    point_in_time = target_settings.get("known_at") or target_settings.get("feature_as_of") or time_spec
    if not definition or not unit or _blank(point_in_time):
        return []

    panels = []
    for entry in models:
        if not isinstance(entry, dict):
            continue
        if _text(entry.get("status")) != VALIDATED_STATUS:
            continue
        if _text(entry.get("task")) != task:
            continue
        model_target = entry.get("target")
        model_target = model_target if isinstance(model_target, dict) else {}
        if _text(model_target.get("definition")) != definition:
            continue
        if _text(model_target.get("unit")) != unit:
            continue
        validation = entry.get("validation")
        validation = validation if isinstance(validation, dict) else {}
        split = validation.get("split")
        split = split if isinstance(split, dict) else {}
        holdout = validation.get("holdout")
        holdout = holdout if isinstance(holdout, dict) else {}
        if not split.get("train_count") or not split.get("test_count"):
            continue
        if not (split.get("time_forward") is True or split.get("group_disjoint") is True):
            continue
        leakage = validation.get("leakage_check")
        leakage = leakage if isinstance(leakage, dict) else {}
        if leakage.get("flags"):
            continue

        metric_text = ""
        if task == "classify":
            metrics = holdout.get("metrics") if isinstance(holdout.get("metrics"), dict) else {}
            baseline = holdout.get("baseline") if isinstance(holdout.get("baseline"), dict) else {}
            gain = _number(holdout.get("gain_balanced_accuracy"))
            min_gain = _number(holdout.get("min_gain"))
            main = _number(metrics.get("balanced_accuracy"))
            base_main = _number(baseline.get("balanced_accuracy"))
            if None in (gain, min_gain, main, base_main) or gain < min_gain:
                continue
            auc = _number(metrics.get("roc_auc"))
            if auc is None:
                auc = _number(metrics.get("roc_auc_ovr_macro"))
            min_auc = _number(holdout.get("min_roc_auc"))
            if auc is not None and min_auc is not None and auc < min_auc:
                continue
            metric_text = (
                f"留出集平衡准确率 {main:.3f}，简单基线 {base_main:.3f}，"
                f"增益 {gain:.3f}（门槛 {min_gain:.2f}）"
            )
            if auc is not None:
                metric_text += f"；AUC {auc:.3f}"
        else:
            metrics = holdout.get("metrics") if isinstance(holdout.get("metrics"), dict) else {}
            gain = _number(holdout.get("gain_relative_mae"))
            min_gain = _number(holdout.get("min_gain"))
            main = _number(metrics.get("mae"))
            head = _number(holdout.get("head_excluded_gain"))
            if None in (gain, min_gain, main) or gain < min_gain:
                continue
            if head is not None and head < min_gain:
                continue
            metric_text = (
                f"留出集 MAE {main:g} {unit}，较简单基线改善 {gain:.1%}"
                f"（门槛 {min_gain:.0%}）"
            )
            if head is not None:
                metric_text += f"；剔除头部后改善 {head:.1%}"

        split_text = _text(split.get("mode")) or "未标注切分"
        if split.get("time_forward") is True:
            split_text += "（时间向前）"
        elif split.get("group_disjoint") is True:
            split_text += "（组织隔离）"
        source_pid = _text(model_target.get("source") or target_settings.get("source"))
        source_field = _text(
            target_settings.get("column") or target_settings.get("sales_field")
            or model_target.get("name") or target_settings.get("source") or "target"
        )
        sources = [(source_pid, source_field)] if source_pid else []
        known = _number(model_target.get("known_subjects"))
        missing = _number(model_target.get("missing_subjects"))
        sample_text = ""
        if known is not None:
            sample_text = f"目标有记录 {int(known)} 家"
            if missing is not None:
                sample_text += f"、未知 {int(missing)} 家"
        title_target = _text(model_target.get("name")) or definition
        entry_key = _text(entry.get("method")) or _text(entry.get("task_label")) or task
        key = "validated_" + _stable_key("", "|".join((task, entry_key, definition, unit)))
        limits = [str(item).strip() for item in entry.get("limits") or () if str(item).strip()]
        panels.append(panel(
            key,
            f"已授权结果验证：{title_target}",
            (
                f"经授权的监督任务在最终留出集上达到“{VALIDATED_STATUS}”：{metric_text}；"
                f"切分 {split_text}，训练/留出 {int(split['train_count'])}/{int(split['test_count'])} 家"
                f"{('，' + sample_text) if sample_text else ''}。"
                "这是模型层面的留出验证，不输出逐企评分、预算或余额预测。"
            ),
            rows=(),
            sources=sources,
            period=_target_period_text(target_settings),
            limit=(
                "；".join(limits)
                + ("；" if limits else "")
                + "只适用于该授权目标、定义、单位、期间和特征值域；随机切分或未通过验证的结果不进入本章。"
            ),
            interpretation="独立结果验证只说明在该样本和期间内优于简单基线，不是因果结论，也不改写客群定义。",
            display="text",
        ))
    return panels


def _target_period_text(target_settings):
    time_spec = target_settings.get("time")
    if isinstance(time_spec, dict):
        if _text(time_spec.get("value")):
            return _text(time_spec.get("value"))
        if _text(time_spec.get("column")):
            return f"按授权列“{_text(time_spec.get('column'))}”确定"
    if _text(time_spec):
        return _text(time_spec)
    for key in ("feature_as_of", "target_month", "feature_month"):
        if _text(target_settings.get(key)):
            return _text(target_settings.get(key))
    return "本次授权结果口径"


# --------------------------------------------------------------------- utils


def _row(ctx, label, members, *, scope=None, known=None, column="", note=""):
    ids = set(getattr(ctx, "ids", ()) or ())
    member_set = {sid for sid in members or () if sid in ids}
    explicitly_scoped = scope is not None
    scope_set = ids if not explicitly_scoped else {sid for sid in scope if sid in ids}
    if explicitly_scoped and not scope_set:
        return None
    known_set = None if known is None else {sid for sid in known if sid in ids}
    if known_set is not None:
        known_set &= scope_set
        member_set &= known_set
    else:
        member_set &= scope_set
    return ctx.row(
        label,
        sorted(member_set),
        scope=sorted(scope_set),
        known=None if known_set is None else sorted(known_set),
        column=column,
        note=note,
    )


def _workforce_year_text(evidence: _Evidence) -> str:
    years = sorted({value for value in evidence.workforce_year.values() if value})
    if not years:
        return "已收录年份的"
    if len(years) == 1:
        return f"{years[0]} 年"
    return f"{('、'.join(years))} 年"


def _workforce_label(evidence: _Evidence) -> str:
    return f"{_workforce_year_text(evidence).rstrip('的')}养老参保人数有记录（含零）"


def _period(ctx):
    value = _text(getattr(ctx, "period", ""))
    return value or f"资料快照，截至 {_as_of(ctx)}"


def _as_of(ctx):
    return _text(getattr(ctx, "as_of", "")) or "资料取得日"


def _panel_keys(fact_panels):
    keys = set()
    for item in fact_panels or ():
        if isinstance(item, dict) and _text(item.get("key")):
            keys.add(_text(item["key"]))
    return keys


def _ref_for(fact_panels, pid, field=""):
    for item in fact_panels or ():
        if not isinstance(item, dict):
            continue
        for source in item.get("sources") or ():
            if not isinstance(source, dict):
                continue
            if source.get("product_id") == pid and (not field or source.get("source_field") == field):
                key = _text(item.get("key"))
                if key:
                    return key
    return None


def _attach_ref(target, fact_panels, pid, field=""):
    ref = _ref_for(fact_panels, pid, field)
    if ref:
        target["ref"] = ref


def _profiles(ctx):
    raw = getattr(ctx, "profiles", None) or {}
    if isinstance(raw, (list, tuple)):
        raw = {item.get("subject_id"): item for item in raw if isinstance(item, dict)}
    if not isinstance(raw, dict):
        return {}
    ids = set(getattr(ctx, "ids", ()) or ())
    return {
        sid: profile for sid, profile in raw.items()
        if sid in ids and isinstance(profile, dict)
    }


def _dedupe_panels(panels, fact_panels):
    used = _panel_keys(fact_panels)
    result = []
    for item in panels:
        if not isinstance(item, dict):
            continue
        key = _text(item.get("key"))
        if not key:
            continue
        if key in used:
            suffix = 2
            while f"{key}_{suffix}" in used:
                suffix += 1
            item = dict(item)
            item["key"] = f"{key}_{suffix}"
            key = item["key"]
        used.add(key)
        result.append(item)
    return result


def segments(ctx, fact_panels):
    """Return chapter 6 cohorts, chapter 6 panels, chapter 7 panels, optional results."""
    profiles = _profiles(ctx)
    evidence = _Evidence(ctx, profiles)
    cohorts = []
    panels = []

    role_cohort, role_panel = _role_cohort(ctx, evidence, profiles, fact_panels)
    if role_cohort is not None:
        cohorts.append(role_cohort)
        if role_panel is not None:
            panels.append(role_panel)

    term_cohorts, term_panels = _term_cohorts(ctx, evidence, profiles, fact_panels)
    cohorts.extend(term_cohorts)
    panels.extend(term_panels)

    if not cohorts:
        no_core = _no_core_panel(ctx, evidence, profiles)
        if no_core is not None:
            panels.append(no_core)

    overlap = _overlap_panel(ctx, cohorts)
    if overlap is not None:
        panels.append(overlap)

    candidate = _multi_entity_candidate(ctx, evidence, fact_panels)
    if candidate is not None:
        panels.append(candidate)

    small_sample = _small_sample_panel(ctx, evidence, fact_panels)
    if small_sample is not None:
        panels.append(small_sample)

    boundary = _boundary_panel(ctx, evidence, profiles)
    if boundary is not None:
        panels.append(boundary)

    panels = _dedupe_panels(panels, fact_panels)
    applications = _dedupe_panels(
        _application_panels(ctx, evidence, cohorts, fact_panels), fact_panels
    )
    known_panels = list(fact_panels or ()) + panels + applications
    validated = _dedupe_panels(validated_result_panels(ctx), known_panels)
    return cohorts, panels, applications, validated
