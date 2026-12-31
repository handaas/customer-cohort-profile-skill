"""Pure, offline research routing for a confirmed customer roster.

The module answers one question without touching the network: given what the
supplier sells and what is already observable about the de-duplicated
customers, which *additional* dimensions are worth a local look, and which
exact not-yet-queried scopes would be worth confirming before any new paid
call?

It returns::

    {
      "interests": ["topic:workforce", "industry", "size", ...],
      "recommendations": [{"cohort_key", "topic", "subject_ids",
                           "product_ids", "question", "reason"}],
      "questions": ["..."],
    }

Mechanism
---------
1. The supplier's ``business`` text is the primary classification signal.
   The user's ``goal`` is an analytical objective, not an offer.  Generic
   sales/marketing objectives in the goal ("共用一套营销方案", "交叉销售")
   never reclassify a bank as an ad agency.  Only when ``business`` is empty
   or slogan-only does the goal fall back, and then objective words are
   stripped first.
2. A small library of plain-language business archetypes ("bank deposits and
   settlement", "industrial equipment / machine vision", "online
   advertising", "channel and retail", ...) supplies *lenses*.  A lens is
   selected only when the offer text contains a specific anchor term.  Broad
   words such as 服务/产品/营销/设备/系统 alone are insufficient; they ask
   for clarification instead of forcing a card.  A weak broad lens does not
   suppress a concrete roster-overlap question: if the offer shares a literal
   tag with observed profiles, that tag and count are named.
3. Every hypothesis needs both sides: an offer-side lens and a real,
   field-level roster signal (industry, business keyword, business scope,
   size, age, qualification flag, registration type).  Enterprise names are
   never read, so a name that looks like a restaurant cannot create a
   restaurant signal.  Registration-scope laundry lists ("生产/制造/技术")
   are not operating evidence.
4. Recommendations use exact subject IDs from one already-defined roster
   group.  A card never borrows members from another group, uses at most one
   explicitly chosen *minimal sufficient* product that answers its question
   (never swapping to another product in the same topic), and is capped at
   three diverse topics.
5. Coverage is respected per subject and product.  ``covered``, ``empty``
   (including a real zero), ``page_limited``/``partial_fetch``, ``error``,
   ``not_applicable`` and unknown terminal states are never re-suggested.
   Only pairs whose coverage is explicitly ``not_queried`` (or absent while
   the product was never attempted) can enter a card.  If a product was
   attempted somewhere but an individual coverage record is missing, the
   pair is treated as unknown and excluded rather than guessed.
6. ``interests`` contains family keys understood by dimension mining:
   ``topic:<catalog_topic>``, ``term:<literal>`` for a few high-relevance
   product/goal/roster labels (never slogans), and the dimensions
   ``keyword``/``industry``/``size``/``geography``/``age``/``qualification``.
   Offer-relevant local topics first, then concrete literal terms, then
   goal-requested dimensions, then the always-present baseline dimensions
   that actually have data.
7. Clarification is deliberately narrow: unclear offer, weak lens, a roster
   with no usable profile facts, or a roster that plainly does not match the
   lens target.  A missing or slogan-only business always asks; the goal is
   never used to infer what the supplier sells.  When every relevant product
   is already attempted there is nothing left to ask, so no question is
   emitted merely to request consent.

No prediction, quality score or "good customer" label is produced.  Reasons
state a concrete observable signal, checked/not-queried counts, the product
name, and a limitation.  They are hypotheses for human verification, not
validated findings or purchase intent.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from typing import Any, Iterable, Mapping, Sequence

from common import ROUTES


# ---------------------------------------------------------------------------
# Catalog-backed constants
# ---------------------------------------------------------------------------

BASE_TOPICS = {"base", "supplement", "identity"}
_TOPIC_ORDER = tuple(
    dict.fromkeys(
        str(route.get("topic") or "")
        for route in ROUTES.values()
        if str(route.get("topic") or "")
    )
)
TOPIC_ORDER = tuple(topic for topic in _TOPIC_ORDER if topic)
DEEP_TOPICS = tuple(topic for topic in TOPIC_ORDER if topic not in BASE_TOPICS)
PRODUCT_NAME_BY_ID = {
    product_id: str(route.get("name") or product_id)
    for product_id, route in ROUTES.items()
}
PRODUCT_ID_BY_NAME = {
    str(route.get("name") or product_id): product_id
    for product_id, route in ROUTES.items()
}
PRODUCTS_BY_TOPIC: dict[str, list[str]] = defaultdict(list)
for _product_id, _route in ROUTES.items():
    _topic = str(_route.get("topic") or "")
    if _topic in DEEP_TOPICS:
        PRODUCTS_BY_TOPIC[_topic].append(_product_id)

TOPIC_LABELS = {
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
    "risk": "法律与经营风险",
}

FLAG_LABELS = {
    "is_above_scale_industry": "规模以上工业",
    "is_above_scale_wholesale_retail": "限额以上批发零售",
    "is_above_scale_accommodation_catering": "限额以上住宿餐饮",
    "is_above_scale_service": "规模以上服务业",
    "has_stock": "公开上市/挂牌标记",
    "is_high_tech": "高新技术企业标记",
    "is_specialized_and_new": "专精特新标记",
    "is_specialized_and_new_giant": "专精特新小巨人标记",
    "is_gazelle": "瞪羚企业标记",
    "is_unicorn": "独角兽企业标记",
    "is_micro": "微型企业标记",
}

QUALIFICATION_FLAGS = (
    "is_high_tech",
    "is_specialized_and_new",
    "is_specialized_and_new_giant",
    "is_gazelle",
    "is_unicorn",
)

# Broad slogans, generic customer words and supplier objectives.  These are
# removed before deciding whether a business description is specific and
# before using offer/goal vocabulary for the open-vocabulary fallback.  Lens
# anchors deliberately bypass this list because they are curated specifics.
GENERIC_TERMS = {
    "服务", "产品", "企业", "公司", "客户", "用户", "业务", "方案",
    "解决方案", "平台", "系统", "项目", "管理", "运营", "营销", "推广",
    "销售", "服务商", "供应商", "合作伙伴", "合作", "优质", "专业",
    "高效", "领先", "创新", "智能", "数字化", "信息化", "一站式",
    "全方位", "综合", "定制", "个性化", "全流程", "闭环", "生态",
    "转型", "升级", "增长", "获客", "转化", "留存", "复购", "私域",
    "公域", "赋能", "助力", "打造", "提升", "优化", "整合", "建设",
    "发展", "分析", "识别", "看清", "分布", "画像", "客群", "名单",
    "现有", "可以", "哪些", "如何", "共用", "一套", "决策", "机会",
    "交叉销售", "续约", "案例", "地区", "区域", "行业", "规模",
    "关键词", "年限", "资质", "金融", "资金", "设备", "技术", "贸易",
    "销售型", "生产型", "批发", "零售", "商务", "咨询", "解决方案商",
    "提供", "交付", "供应", "打造", "定制", "实施", "输出", "开展",
    "做", "帮", "为", "向", "给", "让", "他们", "我们", "我司",
    "本公司", "以及", "用于", "便于", "希望", "想要",
}

# Registration-scope laundry-list words.  A business scope such as
# "生产制造;技术开发;销售" is not proof that the customer operates a plant or
# performs R&D.  Text signals skip these; industry/keyword signals remain the
# stronger operating evidence.
BROAD_SCOPE_TERMS = {
    "生产", "制造", "加工", "装配", "技术", "技术开发", "技术服务",
    "技术咨询", "技术推广", "技术交流", "技术转让", "推广", "销售", "批发",
    "零售", "服务", "咨询", "管理", "经营", "建设", "安装", "项目",
    "贸易", "投资",
}

# Goal-side supplier objectives.  Stripped only when business is unusable
# and the goal is being used as a fallback classification source.
GOAL_OBJECTIVE_TERMS = GENERIC_TERMS | {
    "研究目标", "营销方案", "营销策略", "客户分群", "客群建议", "业务问题",
    "优先", "重点", "关注", "希望", "想要", "便于", "用于", "支持",
}

# Observable customer activity vocabulary per catalog topic.  Used *only* by
# the open-vocabulary fallback when no archetype matched: an offer term that
# also appears in the roster can become a hypothesis.  It is never used to
# rank topics by roster frequency.
TOPIC_VOCAB = {
    "factory": (
        "工厂", "生产", "制造", "产线", "生产线", "车间", "产能", "加工",
        "装配", "厂房", "工艺", "代工", "OEM", "ODM", "产品统计",
    ),
    "channel": (
        "渠道", "经销", "分销", "零售", "门店", "连锁", "加盟", "铺货",
        "终端", "商超", "便利店", "专卖", "代理商", "批发", "会员",
    ),
    "projects": (
        "招投标", "招标", "投标", "中标", "采购项目", "工程项目", "项目",
    ),
    "construction": (
        "建筑", "施工", "工程", "装修", "基建", "市政", "监理", "造价",
        "设计院", "房地产", "建设", "安装",
    ),
    "trade": (
        "进出口", "外贸", "出口", "进口", "跨境", "报关", "海关",
        "国际物流", "货代", "海外", "出海", "贸易",
    ),
    "food_chain": (
        "餐饮", "餐厅", "饭店", "咖啡", "茶饮", "烘焙", "连锁门店",
        "加盟店", "中央厨房", "食品",
    ),
    "estore": (
        "电商", "网店", "店铺", "线上销售", "直播", "平台销售", "旗舰店",
        "商城", "网购", "月销售", "会员运营",
    ),
    "technology": (
        "研发", "专利", "软著", "软件著作权", "软件", "高新", "专精特新",
        "资质", "标准", "实验室", "科技", "SaaS",
    ),
    "office": (
        "办公", "写字楼", "园区", "办公地址", "办公场所", "分支机构",
        "分公司", "门店",
    ),
    "organization": (
        "集团", "母公司", "子公司", "分公司", "分支机构", "控股",
        "参股", "总部", "关联公司",
    ),
    "workforce": (
        "员工", "社保", "用工", "招聘", "人力", "薪酬", "工资", "劳务",
        "人员规模", "参保",
    ),
    "performance": (
        "融资", "营收", "营业收入", "利润", "经营", "纳税", "规上",
        "规模以上", "经营实力",
    ),
    "listed": (
        "上市", "股票", "证券", "披露", "年报", "主板", "创业板",
        "科创板", "新三板",
    ),
    "investment": (
        "对外投资", "股权投资", "投资", "参股", "控股", "子公司", "基金",
        "资产管理",
    ),
    "promotion": (
        "广告", "推广", "营销", "投放", "品牌", "获客", "宣传",
        "新媒体", "直播推广", "搜索引擎", "信息流",
    ),
    "website": (
        "官网", "网站", "域名", "独立站", "备案", "网页", "互联网",
    ),
    "risk": (
        "诉讼", "被执行", "失信", "经营异常", "法律", "合规", "裁判文书",
        "限制高消费", "行政处罚", "风险",
    ),
}

GOAL_DIMENSION_TERMS = {
    "geography": ("地区", "区域", "地域", "省份", "城市", "省市", "分布", "在哪"),
    "industry": ("行业", "产业", "门类"),
    "size": ("规模", "大小", "人员数量"),
    "keyword": ("关键词", "标签", "业务词", "主营"),
    "age": ("成立年限", "成立时间", "注册年限", "企业年龄", "年限"),
    "qualification": ("资质", "高新", "专精特新", "认证", "证书"),
}

DEFAULT_DIMENSION_ORDER = ("keyword", "industry", "size", "geography")
EXTRA_DIMENSION_ORDER = ("age", "qualification")


# ---------------------------------------------------------------------------
# Small generic helpers
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return []


def _list_text(value: Any) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    return [_text(item) for item in _as_list(value) if _text(item)]


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _flag_true(profile: Mapping[str, Any], key: str) -> bool:
    value = profile.get(key)
    if isinstance(value, bool):
        return value
    flags = profile.get("flags")
    if isinstance(flags, Mapping) and isinstance(flags.get(key), bool):
        return bool(flags.get(key))
    return isinstance(value, str) and value.strip().casefold() in {"true", "是", "1"}


def _norm(value: Any) -> str:
    text = unicodedata.normalize("NFKC", _text(value)).casefold()
    return re.sub(r"\s+", "", text)


UNKNOWN_VALUES = frozenset(
    {
        "未知", "未披露", "未查询", "未获取", "暂无", "无", "不适用",
        "—", "-", "n/a", "na", "null", "none", "unknown", "unavailable",
    }
)


def _known_text(value: Any) -> str:
    text = _text(value)
    return "" if not text or _norm(text) in UNKNOWN_VALUES else text


def _clip(value: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", value).strip()
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip("，。；;、 ") + "…"


def _dedupe(items: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = _text(item)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _specific_residue(text: str) -> str:
    """Return text after removing broad slogans, for specificity checks."""

    residue = _norm(text)
    for term in sorted(GENERIC_TERMS, key=len, reverse=True):
        token = _norm(term)
        if token:
            residue = residue.replace(token, "")
    return residue


def _business_is_usable(business: str) -> bool:
    residue = _specific_residue(business)
    return bool(re.search(r"[a-z0-9]{2,}", residue) or re.search(r"[\u4e00-\u9fff]{2,}", residue))


def _goal_signal_text(goal: str) -> str:
    residue = _norm(goal)
    for term in sorted(GOAL_OBJECTIVE_TERMS, key=len, reverse=True):
        token = _norm(term)
        if token:
            residue = residue.replace(token, "")
    return residue


def _offer_phrase(business: str, goal: str, limit: int = 22) -> str:
    text = re.sub(r"\s+", "", business) or re.sub(r"\s+", "", goal)
    text = text.strip("，。；;,.、：:")
    return text[:limit] + ("…" if len(text) > limit else "")


def _products_for_topic(topic: str) -> list[str]:
    products = list(PRODUCTS_BY_TOPIC.get(topic, []))

    def _size(product_id: str) -> tuple[int, str, str]:
        route = ROUTES.get(product_id) or {}
        response = route.get("response") if isinstance(route.get("response"), Mapping) else {}
        fields = response.get("evidence") if isinstance(response, Mapping) else []
        return (
            len(fields) if isinstance(fields, list) else 0,
            PRODUCT_NAME_BY_ID.get(product_id, product_id),
            product_id,
        )

    return sorted(products, key=_size)


# The product named here is the *minimal sufficient* catalog answer for that
# lens/topic question, not a free substitute.  If the named product is already
# attempted for a subject, the pair is skipped; the code never swaps to another
# product in the same topic merely because that other product is unqueried
# (e.g. "已查分支机构" must not become "未查总公司").
HYPOTHESIS_PRODUCTS: dict[tuple[str, str], str] = {
    ("banking_deposits", "organization"): "分支机构",
    ("banking_deposits", "workforce"): "社保信息",
    ("banking_deposits", "performance"): "融资信息",
    ("industrial_equipment", "factory"): "工厂产品统计",
    ("industrial_equipment", "technology"): "专利统计",
    ("industrial_equipment", "workforce"): "企业经营规模",
    ("industrial_equipment", "performance"): "经营实力",
    ("online_advertising", "promotion"): "推广情况",
    ("online_advertising", "estore"): "企业国内外网店概况",
    ("online_advertising", "channel"): "企业渠道信息",
    ("online_advertising", "website"): "域名信息",
    ("channel_retail", "channel"): "企业渠道信息",
    ("channel_retail", "estore"): "企业国内外网店概况",
    ("channel_retail", "food_chain"): "餐饮品牌门店统计",
    ("channel_retail", "office"): "办公地址统计",
    ("trade_export", "trade"): "企业外贸订单地区",
    ("trade_export", "channel"): "企业渠道信息",
    ("trade_export", "estore"): "企业国内外网店概况",
    ("trade_export", "factory"): "工厂产品统计",
    ("software_saas", "technology"): "软著明细",
    ("software_saas", "website"): "域名信息",
    ("software_saas", "estore"): "企业国内外网店概况",
    ("software_saas", "organization"): "分支机构",
    ("construction_engineering", "construction"): "建筑工程项目明细",
    ("construction_engineering", "projects"): "企业招投标信息",
    ("construction_engineering", "technology"): "资质证书明细",
    ("construction_engineering", "organization"): "分支机构",
    ("hr_payroll", "workforce"): "社保信息",
    ("hr_payroll", "performance"): "招聘明细",
    ("hr_payroll", "organization"): "分支机构",
    ("legal_credit", "performance"): "融资信息",
    ("legal_credit", "listed"): "上市公司主营构成分析表详情",
    ("legal_credit", "organization"): "分支机构",
    ("legal_credit", "risk"): "法律诉讼风险概况",
    ("food_supply", "food_chain"): "餐饮品牌门店统计",
    ("food_supply", "channel"): "企业渠道信息",
    ("food_supply", "trade"): "企业外贸订单地区",
    ("food_supply", "estore"): "企业国内外网店概况",
    ("energy_environment", "factory"): "工厂产品统计",
    ("energy_environment", "technology"): "专利统计",
    ("energy_environment", "projects"): "企业招投标信息",
    ("energy_environment", "construction"): "建筑工程项目明细",
    ("office_realestate", "office"): "办公地址统计",
    ("office_realestate", "organization"): "分支机构",
    ("office_realestate", "workforce"): "企业经营规模",
}


def _answer_product(lens_key: str, topic: str) -> list[str]:
    name = HYPOTHESIS_PRODUCTS.get((lens_key, topic))
    if name:
        product_id = PRODUCT_ID_BY_NAME.get(name)
        if product_id and str((ROUTES.get(product_id) or {}).get("topic")) == topic:
            return [product_id]
        return []
    # Open-vocabulary topics have no authored question/product pair; use only
    # the single minimal catalog product for that topic, never a later one.
    return _products_for_topic(topic)[:1]


def _sig(kind: str, terms: Sequence[str], category: str) -> dict[str, Any]:
    """One observable profile predicate.  Multiple specs in a hypothesis
    are unioned (any one is enough), while the evidence phrase keeps the
    category/value pairs that actually matched."""

    return {"kind": kind, "terms": tuple(terms), "category": category}


# ---------------------------------------------------------------------------
# Plain-language business archetypes (lenses)
# ---------------------------------------------------------------------------
#
# Each lens is a supplier-side offer pattern, not an industry prediction about
# the customer.  ``target_terms`` are customer-side descriptors used only to
# detect a clearly mismatched roster.  A hypothesis is a customer-side
# observable signal plus one catalog topic that could test it.

LENSES: tuple[dict[str, Any], ...] = (
    {
        "key": "banking_deposits",
        "label": "银行存贷款、结算与资金管理",
        "anchors": (
            "存款", "结算", "对公账户", "现金管理", "资金归集", "收单",
            "代发工资", "票据", "保理", "供应链金融", "贷款", "存款业务",
            "理财", "保险", "证券", "支付", "账户体系", "金融机构",
        ),
        "broad": ("银行", "金融", "资金", "账户", "对公"),
        "target_terms": (),
        "dimensions": (),
        "weight": 100,
        "clarify": (
            "请说明你提供的是存款/结算、贷款授信、支付收单还是其他金融服务，"
            "以及这批客户与贵机构的关系。"
        ),
        "hypotheses": (
            {
                "topic": "organization",
                "weight": 14,
                "signals": (
                    _sig("enterprise_type", ("分公司", "集团"), "登记类型"),
                    _sig("text", ("分支机构", "分公司", "集团", "控股", "子公司"), "经营范围"),
                    _sig("keyword", ("集团", "控股", "分支机构", "子公司"), "业务关键词"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有多地点或分支结构，适合优先核实分支账户、"
                    "资金归集或统一结算管理场景？"
                ),
                "limit": (
                    "登记类型和经营范围只能提示可能存在多地点或分支结构；公开来源未披露账户数量、"
                    "结算量或存款余额字段，不能据此推断客户会选择本行。"
                ),
            },
            {
                "topic": "investment",
                "weight": 13,
                "signals": (
                    _sig("text", ("对外投资", "股权投资", "投资管理", "资产管理", "参股", "控股"), "经营范围"),
                    _sig("keyword", ("对外投资", "股权投资", "投资管理", "资产管理", "参股", "控股", "基金"), "业务关键词"),
                    _sig("flag", ("has_stock",), "上市标记"),
                    _sig("enterprise_type", ("股份有限公司(上市", "上市、"), "登记类型"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的对外投资或股权结构提示可能存在跨主体资金往来，"
                    "值得先核对结算与现金管理场景？"
                ),
                "limit": (
                    "对外投资是历史累计快照，不代表本期间新增，也不能证明存款意愿；"
                    "上市标记、成立年限与规模本身不是投资证据，只能作为核验范围。"
                ),
            },
            {
                "topic": "workforce",
                "weight": 3,
                "goal_terms": ("工资", "代发", "社保", "薪酬", "用工", "员工"),
                "goal_boost": 12,
                "signals": (
                    _sig("flag", ("is_above_scale_industry", "is_above_scale_wholesale_retail", "is_above_scale_service"), "规模标记"),
                    _sig("size", ("大型企业", "中型企业"), "规模"),
                    _sig("industry", ("制造业", "建筑业", "批发和零售业", "住宿和餐饮业", "交通运输、仓储和邮政业"), "行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些规模以上或用工密集的客户适合优先核实社保缴纳、"
                    "社保代缴与结算账户需求？"
                ),
                "limit": (
                    "规模与行业只能提示用工可能性；社保记录不等于工资代发、存款余额或代发计划。"
                ),
            },
            {
                "topic": "performance",
                "weight": 2,
                "goal_terms": ("授信", "贷款", "融资", "信贷", "信用", "风控"),
                "goal_boost": 12,
                "signals": (
                    _sig("flag", ("has_stock", "is_above_scale_industry", "is_above_scale_wholesale_retail"), "经营标记"),
                    _sig("size", ("大型企业", "中型企业"), "规模"),
                    _sig("keyword", ("融资", "上市", "营业收入", "经营实力"), "业务关键词"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有的公开融资信号，适合先核实授信或融资合作场景？"
                ),
                "limit": (
                    "公开融资记录不等于授信审批或合作意向；这些字段也没有本行的授信、"
                    "存款或结算余额。规模本身不能当作授信或投资依据。"
                ),
            },
        ),
    },
    {
        "key": "industrial_equipment",
        "label": "工业设备、产线自动化与机器视觉",
        "anchors": (
            "机器视觉", "视觉检测", "工业相机", "缺陷检测", "质检设备", "检测设备",
            "自动化设备", "产线设备", "工业设备", "机床", "机器人", "传感器",
            "仪器仪表", "焊接设备", "激光设备", "包装设备", "流水线", "非标设备",
            "工业自动化", "零部件", "模具", "视觉检测设备",
        ),
        "broad": ("设备", "产线", "自动化", "工业", "检测", "质检", "制造", "仪器"),
        "target_terms": (
            "制造", "生产", "工厂", "产线", "车间", "加工", "设备", "工业",
            "汽车", "电子", "医药", "食品", "包装", "机械", "金属", "塑料",
            "化工", "纺织", "服装", "家居", "五金", "模具", "新能源", "新材料",
        ),
        "dimensions": ("qualification",),
        "weight": 100,
        "clarify": (
            "请说明设备类型（如机器视觉/质检、产线自动化、机床或零部件）"
            "和目标制造行业。"
        ),
        "hypotheses": (
            {
                "topic": "factory",
                "weight": 10,
                "signals": (
                    _sig("industry", ("制造业",), "一级行业"),
                    _sig("keyword", ("工厂", "产线", "生产线", "车间", "装配", "产能"), "业务关键词"),
                    _sig("text", ("工厂", "产线", "生产线", "车间", "装配", "产能"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些制造客户的工厂产品信息最适合先判断"
                    "视觉质检可能覆盖的产品与产线？"
                ),
                "limit": (
                    "工厂与产品记录多为登记或公开快照，不代表产线自动化程度、设备缺口或"
                    "采购预算；经营范围里的“生产/制造”字样本身不算工厂证据。"
                ),
            },
            {
                "topic": "technology",
                "weight": 7,
                "signals": (
                    _sig("keyword", ("研发", "专利", "软著", "实验室"), "业务关键词"),
                    _sig("industry", ("科学研究和技术服务业", "信息传输、软件和信息技术服务业"), "一级行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的研发或专利信号说明其工艺复杂度，"
                    "值得优先核对检测设备适配？"
                ),
                "limit": (
                    "专利与研发记录只说明公开技术活动，不能证明客户需要机器视觉或检测设备；"
                    "也不能替代工艺评估。"
                ),
            },
            {
                "topic": "workforce",
                "weight": 5,
                "signals": (
                    _sig("flag", ("is_above_scale_industry",), "规模标记"),
                    _sig("size", ("大型企业", "中型企业"), "规模"),
                    _sig("industry", ("制造业",), "一级行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的规模或用工信号说明其产线体量，"
                    "适合优先安排设备需求访谈？"
                ),
                "limit": (
                    "规模与用工不能推断产线数量、自动化水平或设备投资计划，只能用于安排访谈顺序。"
                ),
            },
            {
                "topic": "performance",
                "weight": 4,
                "signals": (
                    _sig("flag", ("has_stock", "is_above_scale_industry"), "经营标记"),
                    _sig("size", ("大型企业", "中型企业"), "规模"),
                    _sig("keyword", ("融资", "扩产", "投资", "产能"), "业务关键词"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有公开经营实力信号，适合先确认扩产与"
                    "设备投资计划？"
                ),
                "limit": (
                    "公开经营实力、规模或扩产字样不代表设备预算或采购时点；只能作为访谈排期的线索。"
                ),
            },
        ),
    },
    {
        "key": "online_advertising",
        "label": "线上广告、投放与内容代运营",
        "anchors": (
            "广告", "广告投放", "投放", "信息流", "搜索广告", "社交媒体",
            "短视频", "直播投放", "媒介", "代运营", "广告代理", "效果广告",
            "品牌营销", "线上营销", "数字营销", "广告服务", "投放服务",
        ),
        "broad": ("营销", "推广", "品牌", "流量", "广告主"),
        "target_terms": (),
        "dimensions": ("keyword",),
        "weight": 100,
        "clarify": (
            "请说明你提供的是线上广告投放、内容/社媒代运营还是品牌策划，"
            "以及主要投放平台。"
        ),
        "hypotheses": (
            {
                "topic": "promotion",
                "weight": 10,
                "signals": (
                    _sig("keyword", ("广告", "广告制作", "品牌", "品牌营销", "新媒体", "直播", "信息流", "搜索", "投放", "宣传"), "业务关键词"),
                    _sig("text", ("广告", "广告制作", "品牌", "品牌营销", "新媒体", "直播", "信息流", "投放"), "经营范围"),
                    _sig("industry", ("批发和零售业", "住宿和餐饮业", "文化、体育和娱乐业", "居民服务、修理和其他服务业"), "一级行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有广告制作、品牌营销或电商等独立信号；"
                    "他们更像广告主、广告服务商/代理商还是技术推广服务商，哪些适合先核对"
                    "投放承接或渠道合作？"
                ),
                "limit": (
                    "“技术推广”不等于广告营销投放；广告或推广字样也可能来自服务商/代理商，"
                    "不代表该企业自己是广告主，也没有投放预算、花费或效果数据。"
                ),
            },
            {
                "topic": "estore",
                "weight": 8,
                "signals": (
                    _sig("keyword", ("电商", "网店", "店铺", "直播", "线上销售", "旗舰店", "商城", "网购"), "业务关键词"),
                    _sig("text", ("电商", "网店", "店铺", "直播", "线上销售", "旗舰店", "商城"), "经营范围"),
                    _sig("industry", ("批发和零售业",), "一级行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有电商、店铺或直播信号，"
                    "适合先确认线上店铺布局与投放承接方式？"
                ),
                "limit": (
                    "店铺记录是公开快照，不含广告花费或转化；线上店铺存在也不等于有投放需求。"
                ),
            },
            {
                "topic": "channel",
                "weight": 6,
                "signals": (
                    _sig("keyword", ("渠道", "经销", "分销", "门店", "连锁", "加盟", "铺货", "终端"), "业务关键词"),
                    _sig("text", ("渠道", "经销", "分销", "门店", "连锁", "加盟", "铺货"), "经营范围"),
                    _sig("industry", ("批发和零售业", "住宿和餐饮业"), "一级行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户依赖渠道、门店或连锁网络，"
                    "适合按渠道分组设计投放与承接方案？"
                ),
                "limit": (
                    "渠道与门店记录不等于现有广告合作或投放需求，也不能说明各渠道的销售贡献。"
                ),
            },
            {
                "topic": "website",
                "weight": 5,
                "signals": (
                    _sig("keyword", ("官网", "网站", "域名", "独立站", "备案"), "业务关键词"),
                    _sig("text", ("官网", "网站", "域名", "独立站", "备案"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有官网或独立站域名，"
                    "适合先核对投放落地页的归属与基础信息？"
                ),
                "limit": (
                    "域名或备案记录只说明公开域名归属，不等于官网运营质量、流量或广告承接能力。"
                ),
            },
        ),
    },
    {
        "key": "channel_retail",
        "label": "渠道经销、零售门店与加盟连锁",
        "anchors": (
            "渠道", "经销", "分销", "零售", "门店", "加盟", "连锁", "铺货",
            "终端", "商超", "便利店", "零售终端",
        ),
        "broad": ("批发", "销售", "品牌", "网络"),
        "target_terms": (
            "制造", "零售", "批发", "餐饮", "食品", "服装", "家居", "美妆",
            "母婴", "宠物", "门店", "连锁", "品牌", "贸易", "电子商务",
        ),
        "dimensions": ("keyword",),
        "weight": 92,
        "clarify": (
            "请说明你做的是渠道经销、零售门店、加盟连锁还是商超铺货，"
            "以及目标品类。"
        ),
        "hypotheses": (
            {
                "topic": "channel",
                "weight": 10,
                "signals": (
                    _sig("keyword", ("渠道", "经销", "分销", "零售", "门店", "连锁", "加盟", "铺货", "终端", "商超", "便利店"), "业务关键词"),
                    _sig("text", ("渠道", "经销", "分销", "零售", "门店", "连锁", "加盟", "铺货", "终端"), "经营范围"),
                    _sig("industry", ("批发和零售业", "制造业", "住宿和餐饮业"), "一级行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的渠道、经销或门店网络最需要先核实"
                    "铺货与终端覆盖？"
                ),
                "limit": (
                    "渠道与门店记录只说明公开渠道布局，不等于现有合作、销售贡献或扩张计划。"
                ),
            },
            {
                "topic": "estore",
                "weight": 7,
                "signals": (
                    _sig("keyword", ("电商", "网店", "店铺", "直播", "线上销售", "旗舰店", "商城"), "业务关键词"),
                    _sig("text", ("电商", "网店", "店铺", "直播", "线上销售", "旗舰店", "商城"), "经营范围"),
                    _sig("industry", ("批发和零售业",), "一级行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有线上店铺或电商信号，"
                    "适合先核对线上与线下渠道的分工？"
                ),
                "limit": (
                    "线上店铺记录是公开快照，不含销量、利润或渠道投入。"
                ),
            },
            {
                "topic": "food_chain",
                "weight": 6,
                "signals": (
                    _sig("keyword", ("餐饮", "餐厅", "饭店", "咖啡", "茶饮", "烘焙", "连锁门店", "加盟店"), "业务关键词"),
                    _sig("text", ("餐饮", "餐厅", "饭店", "咖啡", "茶饮", "烘焙", "中央厨房"), "经营范围"),
                    _sig("industry", ("住宿和餐饮业",), "一级行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有餐饮或连锁门店信号，"
                    "适合先核对门店扩张与加盟管理场景？"
                ),
                "limit": (
                    "餐饮门店记录不等于加盟体系健康度、单店营收或扩张计划。"
                ),
            },
            {
                "topic": "office",
                "weight": 4,
                "signals": (
                    _sig("keyword", ("门店", "连锁", "办公", "园区", "分支机构"), "业务关键词"),
                    _sig("text", ("门店", "分支机构", "办公地址", "园区"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的门店或办公地点分布，"
                    "适合先核对区域覆盖与渠道管理成本？"
                ),
                "limit": (
                    "办公地址与门店记录只能提示地点分布，不能说明客流、租金或经营效率。"
                ),
            },
        ),
    },
    {
        "key": "trade_export",
        "label": "外贸、跨境与国际物流",
        "anchors": (
            "外贸", "出口", "进口", "跨境", "报关", "国际物流", "货代",
            "供应链", "海外", "出海", "外贸综合服务",
        ),
        "broad": ("贸易", "物流", "运输"),
        "target_terms": (
            "制造", "批发", "零售", "贸易", "物流", "供应链", "进出口",
            "电商", "食品", "服装", "电子", "机械", "化工",
        ),
        "dimensions": ("qualification",),
        "weight": 90,
        "clarify": (
            "请说明你提供的是外贸综服、国际物流、报关、跨境平台还是海外渠道服务。"
        ),
        "hypotheses": (
            {
                "topic": "trade",
                "weight": 10,
                "signals": (
                    _sig("keyword", ("进出口", "外贸", "出口", "进口", "跨境", "报关", "海关", "国际物流", "货代"), "业务关键词"),
                    _sig("text", ("进出口", "外贸", "出口", "进口", "跨境", "报关", "国际物流"), "经营范围"),
                    _sig("industry", ("批发和零售业", "制造业", "交通运输、仓储和邮政业"), "一级行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有外贸订单地区信号，"
                    "适合先核对目标市场与外贸流向？"
                ),
                "limit": (
                    "进出口记录是公开数据快照，不能证明本期间新增订单或物流需求；"
                    "地区与趋势字段也可能为混合口径。"
                ),
            },
            {
                "topic": "channel",
                "weight": 6,
                "signals": (
                    _sig("keyword", ("渠道", "经销", "分销", "门店", "连锁", "加盟"), "业务关键词"),
                    _sig("text", ("渠道", "经销", "分销", "门店", "连锁", "加盟"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的海外渠道或经销网络，"
                    "适合先核对跨境销售与本地化服务需求？"
                ),
                "limit": (
                    "渠道记录不等于海外销售实绩，也不能说明目标国家或本地合作伙伴质量。"
                ),
            },
            {
                "topic": "estore",
                "weight": 6,
                "signals": (
                    _sig("keyword", ("电商", "网店", "店铺", "直播", "线上销售", "跨境电商"), "业务关键词"),
                    _sig("text", ("电商", "网店", "店铺", "直播", "线上销售", "跨境"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有电商或线上销售信号，"
                    "适合先核对跨境店铺与履约方式？"
                ),
                "limit": (
                    "店铺记录是公开快照，不含跨境销售额、退货率或物流成本。"
                ),
            },
            {
                "topic": "factory",
                "weight": 5,
                "signals": (
                    _sig("industry", ("制造业",), "一级行业"),
                    _sig("keyword", ("工厂", "生产", "制造", "产线", "车间", "加工"), "业务关键词"),
                    _sig("text", ("生产", "制造", "加工", "工厂", "产线"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些制造客户的出口产品与产能信息，"
                    "适合先核对跨境供应链与产能匹配？"
                ),
                "limit": (
                    "工厂与产能记录不代表出口订单、产能利用率或采购计划。"
                ),
            },
        ),
    },
    {
        "key": "software_saas",
        "label": "软件、系统与数字化服务",
        "anchors": (
            "软件", "saas", "云服务", "数字化", "信息化", "平台建设",
            "数据平台", "小程序", "erp", "crm", "oa", "会员系统",
            "管理系统", "系统开发", "软件服务",
        ),
        "broad": ("技术", "平台", "系统", "智能", "互联网"),
        "target_terms": (),
        "dimensions": ("qualification",),
        "weight": 88,
        "clarify": (
            "请说明你销售的是哪类软件或系统（如会员、ERP、数据平台），"
            "以及目标客户的使用场景。"
        ),
        "hypotheses": (
            {
                "topic": "technology",
                "weight": 9,
                "signals": (
                    _sig("keyword", ("软件", "系统", "saas", "研发", "数据", "平台", "互联网", "信息"), "业务关键词"),
                    _sig("text", ("软件", "系统", "技术开发", "数据处理", "互联网"), "经营范围"),
                    _sig("industry", ("信息传输、软件和信息技术服务业", "科学研究和技术服务业"), "一级行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有自研软件、软著或研发标签，"
                    "适合先核对其数字化基础？"
                ),
                "limit": (
                    "软著与研发记录不等于现有系统架构、系统缺口、采购预算或替换计划。"
                ),
            },
            {
                "topic": "website",
                "weight": 7,
                "signals": (
                    _sig("keyword", ("官网", "网站", "域名", "独立站", "小程序", "商城"), "业务关键词"),
                    _sig("text", ("官网", "网站", "域名", "独立站", "小程序", "商城"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有官网、独立站或小程序，"
                    "适合先核对线上系统与会员承接场景？"
                ),
                "limit": (
                    "域名或小程序记录不等于系统使用深度、活跃用户或采购意向。"
                ),
            },
            {
                "topic": "estore",
                "weight": 6,
                "signals": (
                    _sig("keyword", ("电商", "网店", "店铺", "直播", "线上销售", "会员运营"), "业务关键词"),
                    _sig("text", ("电商", "网店", "店铺", "直播", "线上销售"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有电商或会员运营信号，"
                    "适合先核对线上交易系统与数据打通场景？"
                ),
                "limit": (
                    "店铺与会员记录是公开快照，不能证明系统缺口或数据整合需求。"
                ),
            },
            {
                "topic": "organization",
                "weight": 4,
                "signals": (
                    _sig("enterprise_type", ("分公司", "集团"), "登记类型"),
                    _sig("keyword", ("集团", "分支机构", "分公司", "连锁", "门店"), "业务关键词"),
                    _sig("text", ("集团", "分支机构", "分公司", "连锁"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的多地点或分支结构，"
                    "适合先核对多组织账号与系统统一管理场景？"
                ),
                "limit": (
                    "组织与分支记录只能提示多地点可能，不能说明现有系统架构或统一管理需求。"
                ),
            },
        ),
    },
    {
        "key": "construction_engineering",
        "label": "建筑工程、地产与工程服务",
        "anchors": (
            "建筑", "工程", "施工", "装修", "基建", "市政", "房地产",
            "设计院", "监理", "造价", "总包", "分包",
        ),
        "broad": ("项目", "建设", "安装"),
        "target_terms": (
            "建筑", "工程", "施工", "房地产", "市政", "装修", "设计",
            "监理", "造价", "基建", "安装",
        ),
        "dimensions": ("qualification",),
        "weight": 88,
        "clarify": (
            "请说明你提供的是施工、设计、监理、造价、建材还是工程数字化服务。"
        ),
        "hypotheses": (
            {
                "topic": "construction",
                "weight": 10,
                "signals": (
                    _sig("industry", ("建筑业", "房地产业"), "一级行业"),
                    _sig("keyword", ("建筑", "施工", "工程", "装修", "市政", "基建", "安装"), "业务关键词"),
                    _sig("text", ("建筑", "施工", "工程", "装修", "市政", "基建", "安装"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的在建工程或施工业务，"
                    "适合先核对项目类型、区域与分包管理场景？"
                ),
                "limit": (
                    "建筑与经营范围记录不等于在建项目数量、合同金额或回款情况。"
                ),
            },
            {
                "topic": "projects",
                "weight": 8,
                "signals": (
                    _sig("keyword", ("招投标", "招标", "投标", "中标", "项目"), "业务关键词"),
                    _sig("text", ("招投标", "招标", "投标", "中标", "项目"), "经营范围"),
                    _sig("industry", ("建筑业",), "一级行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有招投标或工程项目信号，"
                    "适合先核对项目获取方式与合同节奏？"
                ),
                "limit": (
                    "招投标记录是事件快照，不等于当前在建规模、中标概率或采购计划。"
                ),
            },
            {
                "topic": "technology",
                "weight": 5,
                "signals": (
                    _sig("keyword", ("资质", "证书"), "业务关键词"),
                    _sig("flag", ("is_high_tech", "is_specialized_and_new"), "资质标记"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有工程资质或证书，"
                    "适合先核对设计、监理或工程服务资质？"
                ),
                "limit": (
                    "资质与证书记录不等于项目需求或服务采购计划。"
                ),
            },
            {
                "topic": "organization",
                "weight": 4,
                "signals": (
                    _sig("enterprise_type", ("分公司", "集团"), "登记类型"),
                    _sig("keyword", ("集团", "分支机构", "分公司", "控股"), "业务关键词"),
                    _sig("text", ("集团", "分支机构", "分公司", "控股"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的多分支或集团结构，"
                    "适合先核对总部与项目公司的服务范围？"
                ),
                "limit": (
                    "登记结构不能说明集团管控关系、项目归属或采购主体。"
                ),
            },
        ),
    },
    {
        "key": "hr_payroll",
        "label": "人力资源、薪酬社保与用工服务",
        "anchors": (
            "人力资源", "劳务派遣", "招聘", "薪酬", "社保代缴", "工资代发",
            "培训", "外包", "灵活用工", "员工福利", "人力服务",
        ),
        "broad": ("人力", "用工", "员工", "招聘"),
        "target_terms": (),
        "dimensions": (),
        "weight": 86,
        "clarify": (
            "请说明你提供的是招聘、劳务派遣、薪酬社保代缴、培训还是灵活用工服务。"
        ),
        "hypotheses": (
            {
                "topic": "workforce",
                "weight": 10,
                "signals": (
                    _sig("keyword", ("人力", "劳务", "招聘", "社保", "薪酬", "工资", "用工"), "业务关键词"),
                    _sig("flag", ("is_above_scale_industry", "is_above_scale_wholesale_retail", "is_above_scale_service"), "规模标记"),
                    _sig("size", ("大型企业", "中型企业"), "规模"),
                    _sig("industry", ("制造业", "建筑业", "批发和零售业", "住宿和餐饮业", "居民服务、修理和其他服务业"), "一级行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的行业与规模信号说明其用工体量，"
                    "适合先核对社保缴纳或社保代缴场景？"
                ),
                "limit": (
                    "行业与规模只能提示用工可能性；社保记录不等于员工人数、薪酬成本或代缴计划。"
                ),
            },
            {
                "topic": "performance",
                "weight": 5,
                "signals": (
                    _sig("flag", ("has_stock", "is_above_scale_industry", "is_above_scale_service"), "经营标记"),
                    _sig("size", ("大型企业", "中型企业"), "规模"),
                    _sig("keyword", ("融资", "上市", "营业收入", "经营实力"), "业务关键词"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有公开招聘信号，"
                    "适合先核对用工扩张与招聘服务场景？"
                ),
                "limit": (
                    "招聘记录不等于人力预算、岗位缺口或招聘服务采购计划。"
                ),
            },
            {
                "topic": "organization",
                "weight": 4,
                "signals": (
                    _sig("enterprise_type", ("分公司", "集团"), "登记类型"),
                    _sig("keyword", ("集团", "分支机构", "分公司", "连锁"), "业务关键词"),
                    _sig("text", ("集团", "分支机构", "分公司", "连锁"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的多地点或集团结构，"
                    "适合先核对跨地区社保与统一薪酬管理场景？"
                ),
                "limit": (
                    "组织与分支记录不能说明员工归属、社保缴纳地或薪酬管理方式。"
                ),
            },
        ),
    },
    {
        "key": "legal_credit",
        "label": "法律、合规、征信与信用服务",
        "anchors": (
            "法律", "诉讼", "律师", "合规", "风控", "征信", "信用评估",
            "尽职调查", "反欺诈", "审计", "财税", "授信",
        ),
        "broad": ("风险", "信用", "审查", "法律风险"),
        "target_terms": (),
        "dimensions": (),
        "weight": 84,
        "clarify": (
            "请说明你提供的是法律诉讼、合规审查、征信/授信、审计还是财税服务。"
        ),
        "hypotheses": (
            {
                "topic": "performance",
                "weight": 7,
                "signals": (
                    _sig("flag", ("has_stock", "is_above_scale_industry", "is_above_scale_wholesale_retail", "is_above_scale_service"), "经营标记"),
                    _sig("size", ("大型企业", "中型企业"), "规模"),
                    _sig("keyword", ("融资", "上市", "营业收入", "经营实力"), "业务关键词"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有公开融资信号，"
                    "适合先核对融资背景尽职调查或授信服务场景？"
                ),
                "limit": (
                    "公开融资记录不等于信用结论、偿债能力或服务采购意向。"
                ),
            },
            {
                "topic": "listed",
                "weight": 6,
                "signals": (
                    _sig("flag", ("has_stock",), "上市标记"),
                    _sig("enterprise_type", ("股份有限公司(上市", "上市、"), "登记类型"),
                ),
                "question": (
                    "在“{cohort}”中，哪些已上市或挂牌客户，"
                    "适合先核对公开披露中的主营业务构成，用于审计或合规服务分层？"
                ),
                "limit": (
                    "主营业务构成只说明公开披露结构，不代表合规缺口或审计需求。"
                ),
            },
            {
                "topic": "organization",
                "weight": 5,
                "signals": (
                    _sig("enterprise_type", ("分公司", "集团"), "登记类型"),
                    _sig("keyword", ("集团", "分支机构", "分公司", "控股", "子公司"), "业务关键词"),
                    _sig("text", ("集团", "分支机构", "分公司", "控股", "子公司"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的多主体或集团结构，"
                    "适合先核对关联交易、合同主体与合规审查范围？"
                ),
                "limit": (
                    "组织与投资结构不能说明关联交易、诉讼风险或合规缺陷。"
                ),
            },
            {
                "topic": "risk",
                "weight": 5,
                "signals": (
                    _sig("flag", ("is_above_scale_industry", "is_above_scale_wholesale_retail", "is_above_scale_service"), "规模标记"),
                    _sig("size", ("大型企业", "中型企业"), "规模"),
                ),
                "question": (
                    "在“{cohort}”中，哪些规模以上客户的公开法律与经营异常记录，"
                    "需要先按类别做常规核验？"
                ),
                "limit": (
                    "这里只建议核对公开法律/经营异常类别，不构成风险评分或违法判断；"
                    "名单规模与年限本身不是风险信号。"
                ),
            },
        ),
    },
    {
        "key": "food_supply",
        "label": "食材、餐饮供应链与食品服务",
        "anchors": (
            "食材", "餐饮供应链", "食品原料", "冷链", "中央厨房", "饮料",
            "调味品", "食品供应",
        ),
        "broad": ("食品", "餐饮", "供应链"),
        "target_terms": (
            "餐饮", "食品", "饮料", "住宿", "烘焙", "咖啡", "茶饮",
            "连锁", "门店", "商超", "零售",
        ),
        "dimensions": ("qualification",),
        "weight": 82,
        "clarify": (
            "请说明你供应的是食材/食品原料、冷链、中央厨房还是餐饮门店运营服务。"
        ),
        "hypotheses": (
            {
                "topic": "food_chain",
                "weight": 10,
                "signals": (
                    _sig("industry", ("住宿和餐饮业",), "一级行业"),
                    _sig("keyword", ("餐饮", "餐厅", "饭店", "咖啡", "茶饮", "烘焙", "连锁门店", "加盟店", "中央厨房"), "业务关键词"),
                    _sig("text", ("餐饮", "餐厅", "饭店", "咖啡", "茶饮", "烘焙", "中央厨房"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些餐饮客户已有门店网络，"
                    "适合先核对门店数量与分布，并安排食材供应/配送访谈？"
                ),
                "limit": (
                    "门店记录是公开快照，不能说明食材采购额、供应商结构或门店盈利。"
                ),
            },
            {
                "topic": "channel",
                "weight": 7,
                "signals": (
                    _sig("keyword", ("渠道", "经销", "分销", "门店", "连锁", "加盟", "商超", "便利店"), "业务关键词"),
                    _sig("text", ("渠道", "经销", "分销", "门店", "连锁", "加盟", "商超"), "经营范围"),
                    _sig("industry", ("批发和零售业",), "一级行业"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的渠道或商超网络，"
                    "适合先核对食品铺货与经销合作场景？"
                ),
                "limit": (
                    "渠道与商超记录不等于上架销售、采购量或经销合作意愿。"
                ),
            },
            {
                "topic": "trade",
                "weight": 5,
                "signals": (
                    _sig("keyword", ("进出口", "外贸", "出口", "进口", "跨境", "冷链", "报关"), "业务关键词"),
                    _sig("text", ("进出口", "外贸", "出口", "进口", "跨境", "冷链"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有进出口或冷链信号，"
                    "适合先核对跨境食品供应链与履约方式？"
                ),
                "limit": (
                    "进出口与冷链记录是公开数据快照，不等于采购需求、订单量或合规资质。"
                ),
            },
            {
                "topic": "estore",
                "weight": 4,
                "signals": (
                    _sig("keyword", ("电商", "网店", "店铺", "直播", "线上销售"), "业务关键词"),
                    _sig("text", ("电商", "网店", "店铺", "直播", "线上销售"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有线上销售或店铺信号，"
                    "适合先核对食品电商供货与履约场景？"
                ),
                "limit": (
                    "线上店铺记录不含销量、退货率或食品采购量。"
                ),
            },
        ),
    },
    {
        "key": "energy_environment",
        "label": "新能源、节能与环保服务",
        "anchors": (
            "光伏", "储能", "新能源", "节能", "环保", "双碳", "能源管理",
            "充电桩", "电池", "碳管理",
        ),
        "broad": ("能源", "环境", "绿色"),
        "target_terms": (
            "制造", "建筑", "电力", "能源", "化工", "汽车", "电子", "环保",
            "新材料", "新能源", "金属", "园区",
        ),
        "dimensions": ("qualification",),
        "weight": 80,
        "clarify": (
            "请说明你提供的是光伏/储能设备、节能改造、环保工程还是碳管理服务。"
        ),
        "hypotheses": (
            {
                "topic": "factory",
                "weight": 8,
                "signals": (
                    _sig("industry", ("制造业",), "一级行业"),
                    _sig("keyword", ("生产", "制造", "工厂", "产线", "电池", "光伏", "储能", "新能源"), "业务关键词"),
                    _sig("text", ("生产", "制造", "工厂", "产线", "电池", "光伏", "储能"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些工厂客户的产品或产线信息，"
                    "适合先安排用能、储能或节能改造访谈？"
                ),
                "limit": (
                    "工厂与产品记录不等于能耗、用电成本或改造预算。"
                ),
            },
            {
                "topic": "technology",
                "weight": 7,
                "signals": (
                    _sig("keyword", ("研发", "专利", "技术", "高新", "专精特新", "资质", "新能源", "储能"), "业务关键词"),
                    _sig("flag", ("is_high_tech", "is_specialized_and_new", "is_specialized_and_new_giant"), "资质标记"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的研发或资质信号，"
                    "适合先核对新能源技术适配与项目合作场景？"
                ),
                "limit": (
                    "专利与资质不能证明技术适配、项目需求或采购计划。"
                ),
            },
            {
                "topic": "projects",
                "weight": 7,
                "signals": (
                    _sig("keyword", ("招投标", "招标", "投标", "中标", "项目", "工程"), "业务关键词"),
                    _sig("text", ("招投标", "招标", "投标", "中标", "项目", "工程"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有招投标或工程项目信号，"
                    "适合先核对节能/环保项目的获取与实施节奏？"
                ),
                "limit": (
                    "招投标记录是事件快照，不等于在建项目、预算或中标概率。"
                ),
            },
            {
                "topic": "construction",
                "weight": 5,
                "signals": (
                    _sig("industry", ("建筑业",), "一级行业"),
                    _sig("keyword", ("建筑", "施工", "工程", "安装", "市政", "基建"), "业务关键词"),
                    _sig("text", ("建筑", "施工", "工程", "安装", "市政", "基建"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的建筑或安装业务，"
                    "适合先核对光伏/储能工程与节能改造场景？"
                ),
                "limit": (
                    "建筑业务记录不等于能源项目需求、合同金额或实施计划。"
                ),
            },
        ),
    },
    {
        "key": "office_realestate",
        "label": "办公场地、园区与物业服务",
        "anchors": (
            "办公场地", "写字楼", "园区", "物业", "商业地产", "办公室装修",
            "办公租赁", "办公空间",
        ),
        "broad": ("办公", "场地", "空间", "租赁"),
        "target_terms": (),
        "dimensions": (),
        "weight": 78,
        "clarify": (
            "请说明你提供的是办公租赁、园区运营、物业、装修还是办公空间服务。"
        ),
        "hypotheses": (
            {
                "topic": "office",
                "weight": 10,
                "signals": (
                    _sig("keyword", ("办公", "写字楼", "园区", "办公地址", "办公场所", "租赁", "物业", "门店", "分支机构"), "业务关键词"),
                    _sig("text", ("办公", "写字楼", "园区", "办公地址", "办公场所", "租赁", "物业", "门店", "分支机构"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户已有办公地点或园区信号，"
                    "适合先核对场地租赁、扩租或物业服务场景？"
                ),
                "limit": (
                    "办公地址与园区记录只能提示地点分布，不能说明租赁到期、租金或扩租计划。"
                ),
            },
            {
                "topic": "organization",
                "weight": 6,
                "signals": (
                    _sig("enterprise_type", ("分公司", "集团"), "登记类型"),
                    _sig("keyword", ("集团", "分支机构", "分公司", "控股", "子公司"), "业务关键词"),
                    _sig("text", ("集团", "分支机构", "分公司", "控股", "子公司"), "经营范围"),
                ),
                "question": (
                    "在“{cohort}”中，哪些客户的多地点或集团结构，"
                    "适合先核对统一办公选址与空间管理场景？"
                ),
                "limit": (
                    "组织与分支记录不能说明实际办公面积、租约或选址决策权。"
                ),
            },
            {
                "topic": "workforce",
                "weight": 4,
                "signals": (
                    _sig("flag", ("is_above_scale_service", "is_above_scale_industry"), "规模标记"),
                    _sig("size", ("大型企业", "中型企业"), "规模"),
                ),
                "question": (
                    "在“{cohort}”中，哪些规模以上客户的用工与办公需求，"
                    "适合先核对办公空间与配套服务？"
                ),
                "limit": (
                    "规模标记不等于实际办公人数、面积需求或搬迁计划。"
                ),
            },
        ),
    },
)


# ---------------------------------------------------------------------------
# Profile and signal primitives
# ---------------------------------------------------------------------------


def _normalise_profiles(profiles: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in _as_list(profiles):
        if not isinstance(raw, Mapping):
            continue
        profile = dict(raw)
        subject_id = _text(profile.get("subject_id"))
        if not subject_id or subject_id in seen:
            continue
        profile["subject_id"] = subject_id
        seen.add(subject_id)
        result.append(profile)
    return result


def _profile_keywords(profile: Mapping[str, Any]) -> list[str]:
    values = _list_text(profile.get("keywords")) + _list_text(profile.get("tags"))
    return _dedupe(_known_text(value) for value in values if _known_text(value))


def _industry_values(profile: Mapping[str, Any]) -> list[tuple[str, str]]:
    values: list[tuple[str, str]] = []
    for key, label in (
        ("industry_l1", "一级行业"),
        ("industry_l2", "二级行业"),
        ("industry_l3", "三级行业"),
        ("industry_l4", "四级行业"),
        ("industry", "行业"),
    ):
        value = _known_text(profile.get(key))
        if value and (label, value) not in values:
            values.append((label, value))
    return values


def _profile_identity_known(profile: Mapping[str, Any]) -> bool:
    return bool(
        _industry_values(profile)
        or _profile_keywords(profile)
        or _known_text(profile.get("business_scope"))
        or _known_text(profile.get("description"))
    )


def _profile_known(profile: Mapping[str, Any]) -> bool:
    if _profile_identity_known(profile):
        return True
    if (
        _known_text(profile.get("size"))
        or _known_text(profile.get("province"))
        or _known_text(profile.get("city"))
    ):
        return True
    if _known_text(profile.get("enterprise_type")):
        return True
    if _int(profile.get("age_years")) is not None or _int(profile.get("found_year")) is not None:
        return True
    return any(_flag_true(profile, key) for key in FLAG_LABELS)


def _size_matches(value: str, term: str) -> bool:
    value_norm = _norm(value)
    term_norm = _norm(term)
    if not value_norm or not term_norm:
        return False
    if "大型" in term_norm:
        return "大" in value_norm
    if "中型" in term_norm:
        return "中" in value_norm and "大" not in value_norm
    if "小型" in term_norm:
        return "小" in value_norm
    if "微型" in term_norm:
        return "微" in value_norm
    return term_norm in value_norm


def _signal_matches(
    profiles: Sequence[Mapping[str, Any]],
    specs: Sequence[Mapping[str, Any]],
) -> dict[str, list[tuple[str, str]]]:
    """Return matching (category, observable value) pairs per subject.

    Names and social credit codes are never inspected.  Every record below
    points at a field-level profile fact that can be traced back in the
    frozen report.
    """

    matches: dict[str, list[tuple[str, str]]] = defaultdict(list)
    broad_scope = {_norm(term) for term in BROAD_SCOPE_TERMS}
    for profile in profiles:
        subject_id = _text(profile.get("subject_id"))
        if not subject_id:
            continue
        seen: set[tuple[str, str]] = set()

        def add(category: str, value: str) -> None:
            value = _text(value)
            if not value:
                return
            record = (_text(category) or "公开资料", value[:80])
            if record not in seen:
                seen.add(record)
                matches[subject_id].append(record)

        for spec in specs:
            if not isinstance(spec, Mapping):
                continue
            kind = _text(spec.get("kind"))
            category = _text(spec.get("category")) or "公开资料"
            terms = tuple(_text(term) for term in _as_list(spec.get("terms")) if _text(term))
            if kind == "industry":
                for label, value in _industry_values(profile):
                    value_norm = _norm(value)
                    if any(_norm(term) in value_norm for term in terms):
                        add(label, value)
            elif kind == "keyword":
                for value in _profile_keywords(profile):
                    value_norm = _norm(value)
                    if any(_norm(term) in value_norm for term in terms):
                        add(category, value)
            elif kind == "text":
                scope = _known_text(profile.get("business_scope"))
                description = _known_text(profile.get("description"))
                for value, label in ((scope, category), (description, "简介")):
                    if not value:
                        continue
                    value_norm = _norm(value)
                    for term in terms:
                        token = _norm(term)
                        if token and token not in broad_scope and token in value_norm:
                            add(label, term)
            elif kind == "flag":
                for term in terms:
                    if _flag_true(profile, term):
                        add(category, FLAG_LABELS.get(term, term))
            elif kind == "size":
                value = _known_text(profile.get("size"))
                for term in terms:
                    if _size_matches(value, term):
                        add(category, value)
            elif kind == "age":
                age = _int(profile.get("age_years"))
                if age is None:
                    continue
                for term in terms:
                    threshold = _int(term)
                    if threshold is not None and age >= threshold:
                        add(category, f"{threshold}年以上")
            elif kind == "enterprise_type":
                value = _known_text(profile.get("enterprise_type"))
                value_norm = _norm(value)
                for term in terms:
                    if _norm(term) and _norm(term) in value_norm:
                        label = "上市股份有限公司" if "上市" in _norm(term) else term
                        add(category, label)
    return dict(matches)


def _target_sids(profiles: Sequence[Mapping[str, Any]], terms: Sequence[str]) -> set[str]:
    if not terms:
        return set()
    specs = (
        _sig("industry", terms, "行业"),
        _sig("keyword", terms, "业务关键词"),
        _sig("text", terms, "经营范围"),
    )
    return set(_signal_matches(profiles, specs))


def _signal_examples(records: Iterable[tuple[str, str]]) -> str:
    grouped: dict[str, Counter[str]] = defaultdict(Counter)
    for category, value in records:
        if _text(value):
            grouped[_text(category) or "公开资料"][_text(value)] += 1
    if not grouped:
        return "公开资料信号"
    ordered = sorted(grouped.items(), key=lambda item: (-sum(item[1].values()), item[0]))
    parts: list[str] = []
    for category, counter in ordered[:2]:
        values = "、".join(
            f"{value} {count} 家"
            for value, count in sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))[:2]
        )
        parts.append(f"{category}：{values}")
    return "；".join(parts)


# ---------------------------------------------------------------------------
# Coverage-aware product status
# ---------------------------------------------------------------------------


def _coverage_attempted(record: Mapping[str, Any]) -> bool:
    state = _norm(record.get("state"))
    # An unknown non-empty state is treated as terminal rather than as an
    # invitation to query again.
    return state not in {"", "not_queried"}


def _coverage_label(record: Mapping[str, Any]) -> str:
    state = _norm(record.get("state"))
    reason = _norm(record.get("reason"))
    if state in {"", "not_queried"}:
        return "not_queried"
    if "page_limited" in reason or "partial_fetch" in reason or "partial" in reason:
        return "partial"
    if state == "empty":
        return "empty"
    if state == "covered":
        return "covered"
    if state == "error":
        return "error"
    if state == "not_applicable":
        return "not_applicable"
    return "other"


def _coverage_index(coverage: Any) -> dict[tuple[str, str], dict[str, Any]]:
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in _as_list(coverage):
        if not isinstance(raw, Mapping):
            continue
        subject_id = _text(raw.get("subject_id"))
        product_id = _text(raw.get("product_id"))
        if not subject_id or not product_id:
            continue
        record = dict(raw)
        existing = index.get((subject_id, product_id))
        # If duplicate coverage rows disagree, keep the attempted/terminal
        # one so a real attempt is never re-suggested.
        if existing is None or (not _coverage_attempted(existing) and _coverage_attempted(record)):
            index[(subject_id, product_id)] = record
    return index


def _evidence_index(evidence: Any) -> dict[tuple[str, str], int]:
    index: dict[tuple[str, str], int] = defaultdict(int)
    for raw in _as_list(evidence):
        if not isinstance(raw, Mapping):
            continue
        subject_id = _text(raw.get("subject_id") or raw.get("entity_id"))
        product_id = _text(raw.get("product_id"))
        if subject_id and product_id:
            index[(subject_id, product_id)] += 1
    return dict(index)


def _attempt_indexes(
    topic_rows: Any,
    coverage_index: Mapping[tuple[str, str], Mapping[str, Any]],
    evidence_index: Mapping[tuple[str, str], int],
) -> tuple[set[str], set[tuple[str, str]]]:
    global_attempted: set[str] = set()
    for (_subject_id, product_id) in evidence_index:
        global_attempted.add(product_id)
    subject_pairs: set[tuple[str, str]] = set()
    for raw in _as_list(topic_rows):
        if not isinstance(raw, Mapping):
            continue
        product_id = _text(raw.get("product_id"))
        if not product_id:
            continue
        kind = _text(raw.get("row_kind"))
        if kind == "subject":
            subject_id = _text(raw.get("subject_id"))
            if subject_id:
                subject_pairs.add((subject_id, product_id))
                global_attempted.add(product_id)
        elif kind == "summary":
            a = _int(raw.get("A")) or 0
            k = _int(raw.get("K"))
            if a > 0 or (k is not None and k > 0):
                global_attempted.add(product_id)
    for (_subject_id, product_id), record in coverage_index.items():
        if isinstance(record, Mapping) and _coverage_attempted(record):
            global_attempted.add(product_id)
    return global_attempted, subject_pairs


def _pair_status(
    subject_id: str,
    product_id: str,
    coverage_index: Mapping[tuple[str, str], Mapping[str, Any]],
    evidence_index: Mapping[tuple[str, str], int],
    subject_pairs: set[tuple[str, str]],
    global_attempted: set[str],
) -> tuple[str, str]:
    """Return (status, label).

    status is ``attempted``, ``unqueried`` or ``unknown``.  Unknown occurs
    only when the product was attempted somewhere in the run but this exact
    subject/product pair has no coverage record to prove either state.
    """

    coverage = coverage_index.get((subject_id, product_id))
    has_evidence = (subject_id, product_id) in evidence_index
    has_subject_row = (subject_id, product_id) in subject_pairs
    if coverage is not None:
        label = _coverage_label(coverage)
        if label != "not_queried":
            return "attempted", label
        if has_evidence or has_subject_row:
            return "attempted", "evidence"
        return "unqueried", "not_queried"
    if has_evidence or has_subject_row:
        return "attempted", "evidence"
    if product_id in global_attempted:
        return "unknown", "unknown"
    return "unqueried", "not_queried"


# ---------------------------------------------------------------------------
# Roster groups and local evidence
# ---------------------------------------------------------------------------


def _build_scopes(profiles: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    user_groups: dict[str, list[str]] = defaultdict(list)
    rule_groups: dict[str, list[str]] = defaultdict(list)
    ungrouped: list[str] = []
    for profile in profiles:
        subject_id = _text(profile.get("subject_id"))
        if not subject_id:
            continue
        user_keys = _list_text(profile.get("user_groups"))
        rule_keys = _list_text(profile.get("rule_groups"))
        if user_keys:
            for key in user_keys:
                user_groups[key].append(subject_id)
        elif rule_keys:
            for key in rule_keys:
                rule_groups[key].append(subject_id)
        else:
            legacy_keys = _list_text(profile.get("group_ids"))
            if legacy_keys:
                for key in legacy_keys:
                    rule_groups[key].append(subject_id)
            else:
                ungrouped.append(subject_id)
    scopes: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for kind, groups in (("user", user_groups), ("rule", rule_groups)):
        for key in sorted(groups):
            text = _text(key)
            if not text or (kind, text) in seen:
                continue
            seen.add((kind, text))
            scopes.append({"key": text, "kind": kind, "subject_ids": sorted(set(groups[key]))})
    if ungrouped:
        scopes.append({"key": "未分组已确认主体", "kind": "ungrouped", "subject_ids": sorted(set(ungrouped))})
    if not scopes and profiles:
        scopes.append({"key": "已确认名单", "kind": "roster", "subject_ids": sorted({_text(p.get("subject_id")) for p in profiles})})
    return scopes


def _group_conflicts_with_topic(group_key: str, topic: str) -> bool:
    """Skip auto-generated groups that were themselves derived from the same
    topic/keyword; recommending that topic back to its own cohort is
    circular."""

    key = _norm(group_key)
    if not key.startswith("auto:"):
        return False
    if key.startswith("auto:topic:"):
        return key.split(":", 2)[2] == _norm(topic)
    if key.startswith(("auto:kw:", "auto:cross:", "auto:role:")):
        for term in TOPIC_VOCAB.get(topic, ()):
            if _norm(term) and _norm(term) in key:
                return True
        label = _norm(TOPIC_LABELS.get(topic, ""))
        return bool(label and label in key)
    return False


def _local_topics(topic_rows: Any, coverage: Any, evidence: Any) -> set[str]:
    local: set[str] = set()
    for raw in _as_list(topic_rows):
        if not isinstance(raw, Mapping):
            continue
        topic = _text(raw.get("topic"))
        if topic not in DEEP_TOPICS:
            continue
        kind = _text(raw.get("row_kind"))
        if kind == "subject":
            local.add(topic)
        elif kind == "summary":
            k = _int(raw.get("K"))
            if k is not None and k > 0:
                local.add(topic)
    for raw in _as_list(evidence):
        if not isinstance(raw, Mapping):
            continue
        product_id = _text(raw.get("product_id"))
        topic = _text((ROUTES.get(product_id) or {}).get("topic"))
        if topic in DEEP_TOPICS:
            local.add(topic)
    for raw in _as_list(coverage):
        if not isinstance(raw, Mapping):
            continue
        if _norm(raw.get("state")) != "covered":
            continue
        product_id = _text(raw.get("product_id"))
        topic = _text(raw.get("topic")) or _text((ROUTES.get(product_id) or {}).get("topic"))
        if topic in DEEP_TOPICS:
            local.add(topic)
    return local


def _available_dimensions(profiles: Sequence[Mapping[str, Any]]) -> set[str]:
    available: set[str] = set()
    for profile in profiles:
        if _industry_values(profile):
            available.add("industry")
        if _profile_keywords(profile):
            available.add("keyword")
        if _known_text(profile.get("size")):
            available.add("size")
        if _known_text(profile.get("province")) or _known_text(profile.get("city")):
            available.add("geography")
        if _int(profile.get("age_years")) is not None or _int(profile.get("found_year")) is not None:
            available.add("age")
        if any(_flag_true(profile, key) for key in QUALIFICATION_FLAGS):
            available.add("qualification")
    return available


def _goal_dimensions(goal: str) -> list[str]:
    text = _norm(goal)
    found: list[tuple[int, str]] = []
    for dimension, terms in GOAL_DIMENSION_TERMS.items():
        positions = [text.find(_norm(term)) for term in terms if _norm(term) in text]
        if positions:
            found.append((min(positions), dimension))
    return [dimension for _position, dimension in sorted(found)]


# ---------------------------------------------------------------------------
# Offer-side lens selection
# ---------------------------------------------------------------------------


def _matched_phrases(source: str, phrases: Sequence[str]) -> list[str]:
    matched = [term for term in phrases if _norm(term) and _norm(term) in source]
    matched.sort(key=lambda term: (-len(_norm(term)), term))
    # Count the longest phrase once; do not let "广告" and "广告投放"
    # double-score the same span.
    result: list[str] = []
    for term in matched:
        token = _norm(term)
        if any(token in _norm(longer) for longer in result):
            continue
        result.append(term)
    return result


def _match_lens_text(source: str) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    for lens in LENSES:
        anchors = _matched_phrases(source, lens.get("anchors") or ())
        broad = _matched_phrases(source, lens.get("broad") or ())
        broad = [term for term in broad if not any(_norm(term) in _norm(anchor) for anchor in anchors)]
        if anchors:
            score = sum(len(_norm(term)) for term in anchors) * 2 + len(anchors)
            matches.append(
                {
                    "lens": lens,
                    "score": float(score),
                    "confidence": "strong",
                    "matched": list(anchors),
                    "source": "business",
                }
            )
        elif broad:
            score = sum(len(_norm(term)) for term in broad)
            matches.append(
                {
                    "lens": lens,
                    "score": float(score),
                    "confidence": "weak",
                    "matched": list(broad),
                    "source": "business",
                }
            )
    matches.sort(key=lambda item: (-item["score"], -float(item["lens"].get("weight") or 0), item["lens"]["key"]))
    return matches


_TARGET_OFFER_RE = re.compile(
    r"^(?:我们公司|我们|我司|我公司|本公司)?(?:为|向|给|帮)"
    r"(?P<target>[^，。；;,\.]{2,36}?)"
    r"(?:提供|做|销售|卖|交付|供应|打造|定制|实施|输出|开展)"
    r"(?P<offer>.+)$"
)
_OFFER_TARGET_RE = re.compile(
    r"^(?P<offer>[^。；;]+?)[，,。；;]?(?:主要卖给|主要供给|主要销往|主要供应给|卖给|供应给|"
    r"主要面向|面向|主要服务于|服务于|(?:主要|典型)?客户(?:多是|多为|主要是|是|为|包括))"
    r"(?P<target>[^，,。；;]+)[。？!]?$"
)


def split_business(business: str) -> tuple[str, str, bool]:
    """Keep the stated product or service separate from the stated customer type."""

    text = re.sub(r"\s+", "", _text(business))
    if match := _TARGET_OFFER_RE.fullmatch(text) or _OFFER_TARGET_RE.fullmatch(text):
        target = _text(match.group("target"))
        offer = _text(match.group("offer"))
        if offer and _business_is_usable(offer):
            return offer, target, True
    return text, "", False


TARGET_RELATION_TERMS = {
    "连锁", "门店", "集团", "会员", "平台", "系统", "服务", "产品", "项目",
    "渠道", "网络", "品牌", "批发", "零售", "贸易", "制造", "生产", "设备",
    "工业", "企业", "公司", "客户", "机构", "商家", "市场", "行业", "领域",
}

# Small target-customer → industry hints used only to detect a plainly wrong
# roster.  They do not create customer facts; they compare a parsed target
# phrase with observed industry values.
TARGET_INDUSTRY_HINTS = {
    "银行": "金融业",
    "金融机构": "金融业",
    "保险": "金融业",
    "证券": "金融业",
    "医院": "卫生和社会工作",
    "医疗": "卫生和社会工作",
    "餐饮": "住宿和餐饮业",
    "酒店": "住宿和餐饮业",
    "制造": "制造业",
    "工厂": "制造业",
    "建筑": "建筑业",
    "施工": "建筑业",
    "物流": "交通运输、仓储和邮政业",
    "运输": "交通运输、仓储和邮政业",
    "零售": "批发和零售业",
    "批发": "批发和零售业",
    "软件": "信息传输、软件和信息技术服务业",
    "互联网": "信息传输、软件和信息技术服务业",
    "学校": "教育",
    "教育": "教育",
}


def _target_text_match(
    profiles: Sequence[Mapping[str, Any]], target_text: str
) -> tuple[set[str], list[str]] | None:
    """Check whether a parsed customer-side phrase is observable in the roster.

    Only specific keyword/scope labels or industry values count.  Relation
    words ("连锁", "门店", "制造") alone are not enough to prove the roster
    is the target segment.  Returns ``None`` when the target phrase has no
    recognizable roster-specific term, so an unusual but valid phrase never
    blocks a plan by itself.
    """

    target = _text(target_text)
    target_norm = _norm(target)
    if not target_norm or not _business_is_usable(target):
        return None
    matched_terms: list[str] = []
    matched_sids: set[str] = set()

    # 1) Specific keyword/tag/business-scope labels observed on the roster
    #    and present in the target phrase.
    for term in _roster_terms(profiles):
        token = _norm(term)
        if (
            token
            and token in target_norm
            and token not in {_norm(item) for item in TARGET_RELATION_TERMS}
            and _is_meaningful_term(term)
        ):
            matched_terms.append(term)
            matched_sids.update(
                set(
                    _signal_matches(
                        profiles,
                        (
                            _sig("keyword", (term,), "业务关键词"),
                            _sig("text", (term,), "经营范围"),
                        ),
                    )
                )
            )

    # 2) Industry values can express the target even when the literal label is
    #    not a keyword (e.g. target "制造企业" vs industry "制造业").
    industry_terms: set[str] = set()
    for lens in LENSES:
        industry_terms.update(_text(term) for term in lens.get("target_terms") or ())
    for terms in TOPIC_VOCAB.values():
        industry_terms.update(_text(term) for term in terms)
    industry_terms.update(_roster_terms(profiles))
    industry_candidates = [
        term
        for term in industry_terms
        if _is_meaningful_term(term) and _norm(term) and _norm(term) in target_norm
    ]
    if industry_candidates:
        industry_matches = _signal_matches(
            profiles, (_sig("industry", industry_candidates, "行业"),)
        )
        if industry_matches:
            matched_terms.extend(industry_candidates)
            matched_sids.update(set(industry_matches))

    # 3) Common target customer → industry hints.  A hint that matches no
    #    observed industry still counts as a recognizable target term, so a
    #    plainly wrong roster is clarified rather than silently forced.
    for term, industry_hint in TARGET_INDUSTRY_HINTS.items():
        if _norm(term) not in target_norm:
            continue
        matched_terms.append(term)
        hint_matches = _signal_matches(
            profiles, (_sig("industry", (industry_hint,), "行业"),)
        )
        matched_sids.update(set(hint_matches))

    matched_terms = _dedupe(matched_terms)
    if not matched_terms:
        return None
    return matched_sids, matched_terms


def _select_lenses(business: str) -> dict[str, Any]:
    business_usable = _business_is_usable(business)
    offer_text, target_text, parsed = split_business(business)
    # Hard gate: a missing or slogan-only business must ask.  The goal is an
    # analytical objective, never evidence of what the supplier sells.
    matches = (
        _match_lens_text(_norm(offer_text if parsed else business))
        if business_usable
        else []
    )
    strong = [item for item in matches if item["confidence"] == "strong"]
    weak = [item for item in matches if item["confidence"] == "weak"]
    selected_strong: list[dict[str, Any]] = []
    if strong:
        top = strong[0]["score"]
        selected_strong = [item for item in strong[:2] if item["score"] >= top * 0.5]
    ambiguous = (
        len(selected_strong) >= 2
        and selected_strong[1]["score"] >= selected_strong[0]["score"] * 0.9
        and selected_strong[1]["lens"]["key"] != selected_strong[0]["lens"]["key"]
    )
    return {
        "business_usable": business_usable,
        "offer_text": offer_text if business_usable else _text(business),
        "target_text": target_text if business_usable else "",
        "parsed": parsed if business_usable else False,
        "strong": selected_strong,
        "weak": weak[:1],
        "ambiguous": ambiguous,
    }


# ---------------------------------------------------------------------------
# Card construction
# ---------------------------------------------------------------------------


def _scope_title(cohort_key: str) -> str:
    """Human-readable question scope; ``cohort_key`` itself stays stable for
    programmatic submission, but internal ``auto:`` keys are never shown."""

    key = _text(cohort_key)
    if not key:
        return "本组客户"
    normalised = _norm(key)
    if normalised.startswith("auto:topic:"):
        topic = key.split(":", 2)[2]
        return f"有「{TOPIC_LABELS.get(topic, topic)}」资料的主体"
    if normalised.startswith("auto:kw:"):
        return f"标签含「{key.split(':', 2)[2]}」的主体"
    if normalised.startswith("auto:cross:"):
        return f"跨行业共同标签「{key.split(':', 2)[2]}」的主体"
    if normalised.startswith("auto:role:"):
        role = key.split(":", 2)[2].replace("_", "/")
        return f"角色标签为「{role}」的主体"
    if normalised.startswith("auto:flag:"):
        flag = key.split(":", 2)[2]
        return f"标记为「{FLAG_LABELS.get(flag, flag)}」的主体"
    if normalised.startswith("auto:"):
        return "名单中的一个规则客群"
    return key


def _format_question(template: str, cohort_title: str) -> str:
    text = _text(template)
    try:
        text = text.format(cohort=cohort_title)
    except (KeyError, IndexError, ValueError):
        text = f"{text}（范围：{cohort_title}）"
    if not text:
        text = f"在“{cohort_title}”中，最值得先核实哪一项公开业务事实？"
    return _clip(text, 500)


def _build_reason(
    scope_n: int,
    qual: Mapping[str, Sequence[tuple[str, str]]],
    infos: Mapping[str, tuple[str, str]],
    product_id: str,
    topic: str,
    limit: str,
) -> str:
    signal_n = len(qual)
    unqueried_n = sum(1 for status, _label in infos.values() if status == "unqueried")
    unknown_n = sum(1 for status, _label in infos.values() if status == "unknown")
    labels = Counter(label for status, label in infos.values() if status == "attempted")
    label_names = (
        ("covered", "有记录"),
        ("evidence", "已有指标记录"),
        ("empty", "空返回"),
        ("partial", "部分页"),
        ("error", "查询错误"),
        ("not_applicable", "不适用"),
        ("other", "其他终止"),
    )
    details = "、".join(f"{name} {labels[key]} 家" for key, name in label_names if labels.get(key))
    examples = _signal_examples(
        record for records in qual.values() for record in records
    )
    product_name = PRODUCT_NAME_BY_ID.get(product_id, product_id)
    topic_label = TOPIC_LABELS.get(topic, topic)
    parts = [f"本群 {scope_n} 家已确认主体中，{signal_n} 家有可追溯公开信号（{examples}）。"]
    checked_n = sum(labels.values())
    if checked_n:
        parts.append(
            f"产品“{product_name}”（{topic_label}）已查询或终止 {checked_n} 家"
            f"（{details}），{unqueried_n} 家尚未查询。"
        )
    else:
        parts.append(
            f"产品“{product_name}”（{topic_label}）在本群尚未查询，"
            f"{unqueried_n} 家可作为首个核验范围。"
        )
    if unknown_n:
        parts.append(f"另有 {unknown_n} 家覆盖状态不明，未纳入建议。")
    parts.append("本卡只列未查询主体；这是待确认的核验假设，不是采购意向或预测。")
    if _text(limit):
        parts.append(f"边界：{_text(limit)}")
    return _clip("".join(parts), 500)


def _cards_for_lens(
    lens: Mapping[str, Any],
    lens_score: float,
    profiles: Sequence[Mapping[str, Any]],
    scopes: Sequence[Mapping[str, Any]],
    target_sids: set[str] | None,
    coverage_index: Mapping[tuple[str, str], Mapping[str, Any]],
    evidence_index: Mapping[tuple[str, str], int],
    subject_pairs: set[tuple[str, str]],
    global_attempted: set[str],
    local_topics: set[str],
    goal_text: str = "",
) -> tuple[list[dict[str, Any]], Counter]:
    cards: list[dict[str, Any]] = []
    stats: Counter = Counter()
    lens_key = _text(lens.get("key"))
    goal_norm = _norm(goal_text)
    for hypothesis in lens.get("hypotheses") or ():
        if not isinstance(hypothesis, Mapping):
            continue
        topic = _text(hypothesis.get("topic"))
        products = _answer_product(lens_key, topic)
        if not topic or not products:
            continue
        matches = _signal_matches(profiles, hypothesis.get("signals") or ())
        if not matches:
            continue
        for scope in scopes:
            cohort_key = _text(scope.get("key"))
            if not cohort_key or _group_conflicts_with_topic(cohort_key, topic):
                continue
            scope_ids = set(scope.get("subject_ids") or [])
            qual = {
                subject_id: records
                for subject_id, records in matches.items()
                if subject_id in scope_ids
            }
            if target_sids is not None:
                qual = {
                    subject_id: records
                    for subject_id, records in qual.items()
                    if subject_id in target_sids
                }
            if len(qual) < 2:
                continue
            stats["signal_hypotheses"] += 1
            product_id = products[0]
            infos = {
                subject_id: _pair_status(
                    subject_id,
                    product_id,
                    coverage_index,
                    evidence_index,
                    subject_pairs,
                    global_attempted,
                )
                for subject_id in qual
            }
            unqueried = sorted(
                subject_id
                for subject_id, (status, _label) in infos.items()
                if status == "unqueried"
            )
            if len(unqueried) < 2:
                stats["no_gap"] += 1
                continue
            attempted_n = sum(1 for status, _label in infos.values() if status == "attempted")
            concentration = len(qual) / max(1, len(scope_ids))
            score = lens_score
            score += float(hypothesis.get("weight") or 0)
            score += min(len(unqueried), 8) * 0.6
            score += min(len(qual), 8) * 0.15
            if 0 < attempted_n < len(qual):
                score += 0.8
            if concentration > 0.85 and len(scope_ids) >= 5:
                score -= 1.5
            if topic in local_topics:
                score += 0.5
            goal_terms = tuple(_text(term) for term in _as_list(hypothesis.get("goal_terms")))
            if goal_terms and any(_norm(term) in goal_norm for term in goal_terms if _norm(term)):
                score += float(hypothesis.get("goal_boost") or 0)
            cards.append(
                {
                    "cohort_key": cohort_key,
                    "topic": topic,
                    "subject_ids": unqueried,
                    "product_ids": [product_id],
                    "question": _format_question(
                        _text(hypothesis.get("question")), _scope_title(cohort_key)
                    ),
                    "reason": _build_reason(
                        len(scope_ids),
                        qual,
                        infos,
                        product_id,
                        topic,
                        _text(hypothesis.get("limit")),
                    ),
                    "_score": score,
                    "_lens_key": lens_key,
                    "_topic_order": TOPIC_ORDER.index(topic) if topic in TOPIC_ORDER else 99,
                }
            )
            stats["gap_hypotheses"] += 1
    return cards, stats


# ---------------------------------------------------------------------------
# Open-vocabulary fallback (no archetype matched)
# ---------------------------------------------------------------------------


def _is_meaningful_term(term: str) -> bool:
    text = _text(term)
    if len(text) < 2 or len(text) > 30:
        return False
    normalised = _norm(text)
    if normalised in UNKNOWN_VALUES:
        return False
    if normalised in {_norm(generic) for generic in GENERIC_TERMS}:
        return False
    residue = _specific_residue(text)
    return bool(re.search(r"[a-z0-9]{2,}", residue) or re.search(r"[\u4e00-\u9fff]{2,}", residue))


def _roster_terms(profiles: Sequence[Mapping[str, Any]]) -> list[str]:
    terms: set[str] = set()
    for profile in profiles:
        for value in _profile_keywords(profile):
            if _is_meaningful_term(value):
                terms.add(value)
        for _label, value in _industry_values(profile):
            if _is_meaningful_term(value):
                terms.add(value)
        scope = _known_text(profile.get("business_scope"))
        for segment in re.split(r"[;；,，、/|]", scope):
            segment = _known_text(segment)
            if _is_meaningful_term(segment):
                terms.add(segment)
    return sorted(terms, key=lambda value: (-len(value), value))


def _overlap_terms(
    profiles: Sequence[Mapping[str, Any]], open_text: str
) -> list[tuple[str, int]]:
    """Literal roster labels present in the offer text, with subject counts.

    The count is what lets a clarification name the observed target instead
    of asking generically which channel the supplier means.
    """

    found: dict[str, int] = {}
    for term in _roster_terms(profiles):
        token = _norm(term)
        if not token or token not in open_text:
            continue
        matches = _signal_matches(
            profiles,
            (
                _sig("keyword", (term,), "业务关键词"),
                _sig("industry", (term,), "行业"),
                _sig("text", (term,), "经营范围"),
            ),
        )
        if matches:
            found[term] = len(matches)
    ordered = sorted(found.items(), key=lambda item: (-item[1], -len(_norm(item[0])), item[0]))
    return ordered[:6]


def _open_vocabulary(
    business: str,
    goal: str,
    profiles: Sequence[Mapping[str, Any]],
    scopes: Sequence[Mapping[str, Any]],
    coverage_index: Mapping[tuple[str, str], Mapping[str, Any]],
    evidence_index: Mapping[tuple[str, str], int],
    subject_pairs: set[tuple[str, str]],
    global_attempted: set[str],
    local_topics: set[str],
) -> tuple[list[dict[str, Any]], Counter, list[str], list[tuple[str, int]]]:
    open_text = _norm(business) + _norm(_goal_signal_text(goal))
    generic_norm = {_norm(generic) for generic in GENERIC_TERMS}
    topic_terms: dict[str, list[str]] = {}
    for topic in DEEP_TOPICS:
        terms: list[str] = []
        for term in TOPIC_VOCAB.get(topic, ()):
            token = _norm(term)
            if len(token) < 2 or token in generic_norm:
                continue
            if token in open_text:
                terms.append(term)
        if terms:
            topic_terms[topic] = sorted({term for term in terms}, key=lambda value: (-len(_norm(value)), value))
    hypotheses: list[dict[str, Any]] = []
    open_topics: list[str] = []
    offer_phrase = _offer_phrase(business, goal)
    for topic in DEEP_TOPICS:
        for term in topic_terms.get(topic, ()):
            specs = (
                _sig("keyword", (term,), "业务关键词"),
                _sig("industry", (term,), "行业"),
                _sig("text", (term,), "经营范围"),
            )
            if len(_signal_matches(profiles, specs)) < 2:
                continue
            hypotheses.append(
                {
                    "topic": topic,
                    "weight": 6 + min(len(_norm(term)), 6) * 0.2,
                    "signals": specs,
                    "question": (
                        f"在“{{cohort}}”中，哪些客户已出现“{term}”这一公开经营信号，"
                        f"适合先核对“{offer_phrase}”的落地场景？"
                    ),
                    "limit": (
                        "该卡片只把业务词与名单公开标签的交集作为核验假设；"
                        "公开记录不代表采购意向、预算或效果。"
                    ),
                }
            )
            open_topics.append(topic)
            break
    overlap = _overlap_terms(profiles, open_text)
    if not hypotheses:
        return [], Counter(), [], overlap
    lens = {
        "key": "open_vocabulary",
        "label": "业务词线索",
        "anchors": (),
        "broad": (),
        "target_terms": (),
        "dimensions": (),
        "weight": 10,
        "hypotheses": tuple(hypotheses),
    }
    cards, stats = _cards_for_lens(
        lens,
        20.0,
        profiles,
        scopes,
        None,
        coverage_index,
        evidence_index,
        subject_pairs,
        global_attempted,
        local_topics,
        goal,
    )
    return cards, stats, _dedupe(open_topics), overlap


# ---------------------------------------------------------------------------
# Selection and interests
# ---------------------------------------------------------------------------


def _select_cards(cards: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(
        cards,
        key=lambda card: (
            -float(card.get("_score") or 0),
            int(card.get("_topic_order") or 99),
            _text(card.get("cohort_key")),
            _text(card.get("topic")),
            tuple(card.get("subject_ids") or []),
        ),
    )
    chosen: list[dict[str, Any]] = []
    seen_topics: set[str] = set()
    for card in ordered:
        topic = _text(card.get("topic"))
        if not topic or topic in seen_topics:
            continue
        seen_topics.add(topic)
        chosen.append(dict(card))
        if len(chosen) >= 3:
            break
    return chosen


def _public_card(card: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "cohort_key": _text(card.get("cohort_key")),
        "topic": _text(card.get("topic")),
        "subject_ids": _dedupe(_text(item) for item in _as_list(card.get("subject_ids"))),
        "product_ids": _dedupe(_text(item) for item in _as_list(card.get("product_ids")))[:1],
        "question": _clip(_text(card.get("question")), 500),
        "reason": _clip(_text(card.get("reason")), 500),
    }


LITERAL_TERM_STOP = GENERIC_TERMS | BROAD_SCOPE_TERMS | {
    "企业管理", "管理咨询", "信息咨询", "商务服务", "供应链管理",
    "技术服务", "技术咨询", "技术开发", "批发", "零售", "贸易", "销售",
}


def _offer_topic_terms(business: str, goal: str) -> list[str]:
    text = _norm(business) + _norm(_goal_signal_text(goal))
    blocked = {_norm(stop) for stop in LITERAL_TERM_STOP}
    terms: list[str] = []
    for vocabulary in TOPIC_VOCAB.values():
        for term in vocabulary:
            token = _norm(term)
            if len(token) >= 2 and token not in blocked and token in text:
                terms.append(term)
    return _dedupe(terms)


def _literal_terms(
    selection: Mapping[str, Any],
    profiles: Sequence[Mapping[str, Any]],
    goal: str,
    extra_terms: Sequence[str] = (),
) -> list[str]:
    """A handful of literal, high-relevance labels for targeted local mining.

    Sources are the matched offer anchors, concrete goal anchors belonging to
    the selected lens, open-vocabulary offer terms, and keyword/scope labels
    observed on at least two roster subjects.  Slogans, broad registration
    laundry-list words and one-off labels are excluded.
    """

    candidates: list[str] = []
    goal_norm = _norm(goal)
    for match in selection.get("strong") or []:
        lens = match.get("lens") or {}
        for term in match.get("matched") or []:
            candidates.append(_text(term))
        for term in lens.get("anchors") or ():
            if _norm(term) and _norm(term) in goal_norm:
                candidates.append(_text(term))
    candidates.extend(_text(term) for term in extra_terms)

    counts: Counter = Counter()
    for match in selection.get("strong") or []:
        lens = match.get("lens") or {}
        for hypothesis in lens.get("hypotheses") or ():
            matches = _signal_matches(profiles, hypothesis.get("signals") or ())
            for records in matches.values():
                for category, value in records:
                    if category in {"业务关键词", "经营范围", "简介"}:
                        counts[value] += 1
    for value, count in sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0]))):
        if count >= 2:
            candidates.append(value)

    blocked = {_norm(stop) for stop in LITERAL_TERM_STOP}
    result: list[str] = []
    for term in _dedupe(candidates):
        token = _norm(term)
        if not token or len(token) < 2 or len(token) > 16:
            continue
        if token in blocked or not _is_meaningful_term(term):
            continue
        if any(token in _norm(existing) for existing in result):
            continue
        result.append(term)
        if len(result) >= 3:
            break
    return result


def _build_interests(
    relevant_topics: Sequence[str],
    local_topics: set[str],
    profiles: Sequence[Mapping[str, Any]],
    goal: str,
    lens_dimensions: Sequence[str],
    literal_terms: Sequence[str] = (),
) -> list[str]:
    available = _available_dimensions(profiles)
    topics = [topic for topic in _dedupe(relevant_topics) if topic in local_topics][:3]
    tokens = [f"topic:{topic}" for topic in topics]
    for term in literal_terms[:3]:
        tokens.append(f"term:{term}")
    requested = _goal_dimensions(goal)
    extras = set(lens_dimensions)
    for dimension in requested:
        if dimension in available:
            tokens.append(dimension)
    # Baseline is always shown when the data exists, even if the goal did not
    # mention it.  A goal asking for geography never turns geography into a
    # recommendation driver; it only raises the local-discovery priority.
    for dimension in DEFAULT_DIMENSION_ORDER:
        if dimension in available:
            tokens.append(dimension)
    for dimension in EXTRA_DIMENSION_ORDER:
        if dimension in available and (dimension in extras or dimension in requested):
            tokens.append(dimension)
    return _dedupe(tokens)[:12]


# ---------------------------------------------------------------------------
# Clarifying questions
# ---------------------------------------------------------------------------


def _business_question() -> str:
    return _clip(
        "请补充你向这批企业销售的具体产品/服务与目标客户类型（例如银行结算、"
        "工业质检设备、线上广告投放），以及这次最想先判断的一个业务问题。",
        300,
    )


def _weak_lens_question(match: Mapping[str, Any]) -> str:
    lens = match.get("lens") or {}
    clarify = _text(lens.get("clarify")) or "请补充具体产品、交付方式和目标客户类型。"
    return _clip(
        f"“{_text(lens.get('label'))}”可以对应多种具体服务，当前业务描述只有宽泛词。{clarify}",
        320,
    )


def _target_mismatch_question(lens: Mapping[str, Any], known: int) -> str:
    examples = "、".join(_as_list(lens.get("target_terms"))[:7])
    example_text = f"（如{examples}）" if examples else ""
    return _clip(
        f"名单中可判断行业/主营的 {known} 家与“{_text(lens.get('label'))}”的目标客户"
        f"{example_text}交集不足；请确认这批客户是否为目标客户，或补充设备/服务适用的"
        "行业与场景。",
        360,
    )


def _target_text_mismatch_question(target_text: str, matched_terms: Sequence[str], known: int) -> str:
    examples = "、".join(_dedupe(matched_terms)[:5])
    target_hint = f"（识别到的目标词：{examples}）" if examples else ""
    return _clip(
        f"名单中可判断行业/主营的 {known} 家与业务描述中的目标客户“{target_text}”"
        f"交集不足{target_hint}；请确认这批客户是否为目标客户，或补充客户类型与适用场景。",
        360,
    )


def _no_evidence_question(confirmed_count: int) -> str:
    if confirmed_count:
        prefix = f"身份已确权 {confirmed_count} 家，但"
    else:
        prefix = "当前名单"
    return _clip(
        prefix
        + "经营证据不足（行业、经营范围、业务关键词等未取得或为未知），"
        "不能判断适用群；请补充客户主营业务/与你业务的关系，或说明目标行业与场景。",
        300,
    )


def _empty_roster_question() -> str:
    return _clip(
        "名单中还没有可用的已确认主体；请先完成名单确权，或补充客户行业/业务关键词后"
        "再生成本地发现。",
        220,
    )


def _no_signal_question(lens: Mapping[str, Any]) -> str:
    return _clip(
        f"名单中已有可核对资料，但没有出现与“{_text(lens.get('label'))}”直接相关的"
        "行业、关键词或规模信号；请说明这批客户与你的交易关系，或最想先核实的一个场景"
        "（如已购产品、产线、门店、线上渠道）。",
        320,
    )


def _overlap_phrase(overlap: Sequence[tuple[str, int]]) -> str:
    parts = [
        f"{count} 家带「{term}」标签"
        for term, count in overlap[:4]
        if _text(term) and count
    ]
    return "、".join(parts) + "的客户" if parts else ""


def _open_question(
    overlap: Sequence[tuple[str, int]], offer_phrase: str, target_text: str = ""
) -> str:
    listed = _overlap_phrase(overlap)
    if listed:
        record_hint = (
            "样品/留样台账、合同或渠道清单"
            if ("样品" in offer_phrase or "留样" in offer_phrase)
            else "业务台账、合同或渠道清单"
        )
        return _clip(
            f"名单中有 {listed}。请说明他们在“{offer_phrase}”中"
            f"是品牌方、经销商还是终端客户，以及你目前有哪些{record_hint}可用于核验。",
            360,
        )
    if _text(target_text):
        return _clip(
            f"名单与目标客户“{_text(target_text)}”有可观察交集，但业务词“{offer_phrase}”"
            "还没有对应到名单中可核验的行业或关键词；请说明这些客户与你业务的关系，"
            "或最想先验证的一个场景。",
            340,
        )
    return _clip(
        f"未能把“{offer_phrase}”与名单中已观察到的行业/关键词对应起来；请补充目标客户"
        "类型或一个可观察的经营场景（如门店、产线、线上店铺）。",
        300,
    )


def _ambiguous_lens_question(first: Mapping[str, Any], second: Mapping[str, Any]) -> str:
    return _clip(
        f"业务描述同时指向“{_text(first.get('label'))}”和“{_text(second.get('label'))}”；"
        f"本次按“{_text(first.get('label'))}”排了少量核验建议。若应优先看"
        f"“{_text(second.get('label'))}”，请在研究目标中说明。",
        320,
    )


def _plan_questions(
    selection: Mapping[str, Any],
    cards: Sequence[Mapping[str, Any]],
    stats: Mapping[str, int],
    profiles: Sequence[Mapping[str, Any]],
    target_no_fit_lenses: Sequence[Mapping[str, Any]],
    target_text_mismatch: tuple[str, Sequence[str]] | None,
    overlap: Sequence[tuple[str, int]],
    business: str,
    goal: str,
) -> list[str]:
    if not profiles:
        return [_empty_roster_question()]
    if not selection.get("business_usable"):
        return [_business_question()]
    known_identity = sum(1 for profile in profiles if _profile_identity_known(profile))
    if target_text_mismatch:
        if known_identity < 2:
            return [_no_evidence_question(len(profiles))]
        return [
            _target_text_mismatch_question(
                target_text_mismatch[0],
                target_text_mismatch[1],
                known_identity,
            )
        ]
    strong = list(selection.get("strong") or [])
    weak = list(selection.get("weak") or [])
    if not strong:
        if cards:
            return []
        if int(stats.get("signal_hypotheses") or 0) > 0:
            # Signals existed but the remaining gap was too thin or already
            # checked; do not ask for another query merely to ask.
            return []
        if known_identity == 0:
            return [_no_evidence_question(len(profiles))]
        if weak and not overlap:
            return [_weak_lens_question(weak[0])]
        return [
            _open_question(
                overlap,
                _offer_phrase(business, goal),
                _text(selection.get("target_text")),
            )
        ]
    if cards:
        if selection.get("ambiguous") and len(strong) >= 2:
            return [_ambiguous_lens_question(strong[0]["lens"], strong[1]["lens"])]
        return []
    if target_no_fit_lenses:
        return [_target_mismatch_question(target_no_fit_lenses[0], known_identity)]
    if int(stats.get("signal_hypotheses") or 0) > 0:
        return []
    if known_identity == 0:
        return [_no_evidence_question(len(profiles))]
    return [_no_signal_question(strong[0]["lens"])]


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def build_research_plan(
    business: Any,
    goal: Any,
    profiles: Any,
    topic_rows: Any,
    coverage: Any,
    evidence: Any,
) -> dict[str, Any]:
    """Build the offline research plan from normalized report data only.

    The function is pure: it reads no files, calls no service, writes nothing
    and does not mutate the input lists.
    """

    business_text = _text(business)
    goal_text = _text(goal)
    profile_rows = _normalise_profiles(profiles)
    coverage_index = _coverage_index(coverage)
    evidence_index = _evidence_index(evidence)
    global_attempted, subject_pairs = _attempt_indexes(
        topic_rows, coverage_index, evidence_index
    )
    local_topics = _local_topics(topic_rows, coverage, evidence)
    scopes = _build_scopes(profile_rows)
    identity_known_n = sum(1 for profile in profile_rows if _profile_identity_known(profile))
    selection = _select_lenses(business_text)

    target_text_mismatch: tuple[str, list[str]] | None = None
    if (
        selection["business_usable"]
        and selection.get("parsed")
        and _text(selection.get("target_text"))
        and identity_known_n >= 2
    ):
        target_match = _target_text_match(profile_rows, _text(selection.get("target_text")))
        if target_match is not None:
            matched_sids, matched_terms = target_match
            if len(matched_sids) < 2:
                target_text_mismatch = (_text(selection.get("target_text")), matched_terms)

    cards: list[dict[str, Any]] = []
    stats: Counter = Counter()
    selected_lenses: list[Mapping[str, Any]] = []
    target_no_fit_lenses: list[Mapping[str, Any]] = []
    target_no_fit_keys: set[str] = set()
    open_topics: list[str] = []
    overlap: list[tuple[str, int]] = []

    if not target_text_mismatch and selection["business_usable"] and selection["strong"]:
        for index, match in enumerate(selection["strong"]):
            lens = match["lens"]
            target_sids: set[str] | None = None
            if lens.get("target_terms"):
                target_sids = _target_sids(profile_rows, lens["target_terms"])
                if identity_known_n >= 2 and len(target_sids) < 2:
                    target_no_fit_lenses.append(lens)
                    target_no_fit_keys.add(_text(lens.get("key")))
                    stats["target_mismatch"] += 1
                    continue
            lens_score = (100.0 if index == 0 else 45.0) + float(match["score"]) * 0.05
            lens_cards, lens_stats = _cards_for_lens(
                lens,
                lens_score,
                profile_rows,
                scopes,
                target_sids,
                coverage_index,
                evidence_index,
                subject_pairs,
                global_attempted,
                local_topics,
                goal_text,
            )
            cards.extend(lens_cards)
            stats.update(lens_stats)
            selected_lenses.append(lens)
    elif not target_text_mismatch and selection["business_usable"]:
        offer_text = _text(selection.get("offer_text")) or business_text
        open_cards, open_stats, open_topics, overlap = _open_vocabulary(
            offer_text,
            "",
            profile_rows,
            scopes,
            coverage_index,
            evidence_index,
            subject_pairs,
            global_attempted,
            local_topics,
        )
        cards.extend(open_cards)
        stats.update(open_stats)

    chosen = _select_cards(cards)
    recommendations = [_public_card(card) for card in chosen]

    relevant_topics: list[str] = []
    if selection["business_usable"] and not target_text_mismatch:
        for match in selection["strong"]:
            lens = match["lens"]
            if _text(lens.get("key")) in target_no_fit_keys:
                continue
            hypotheses = list(lens.get("hypotheses") or ())
            hypotheses.sort(
                key=lambda hypothesis: (
                    -float(hypothesis.get("weight") or 0),
                    TOPIC_ORDER.index(_text(hypothesis.get("topic")))
                    if _text(hypothesis.get("topic")) in TOPIC_ORDER
                    else 99,
                )
            )
            for hypothesis in hypotheses:
                topic = _text(hypothesis.get("topic"))
                if topic:
                    relevant_topics.append(topic)
        relevant_topics.extend(open_topics)

    lens_dimensions: list[str] = []
    for lens in selected_lenses:
        lens_dimensions.extend(_as_list(lens.get("dimensions")))

    offer_text = _text(selection.get("offer_text")) or business_text
    if (
        selection["business_usable"]
        and not target_text_mismatch
        and any(_profile_known(profile) for profile in profile_rows)
    ):
        literal_terms = _literal_terms(
            selection,
            profile_rows,
            goal_text,
            (
                _offer_topic_terms(offer_text, "")
                + [term for term, _count in overlap[:3]]
            ),
        )
    else:
        literal_terms = []
    interests = _build_interests(
        relevant_topics,
        local_topics,
        profile_rows,
        goal_text,
        lens_dimensions,
        literal_terms,
    )
    questions = _plan_questions(
        selection,
        chosen,
        stats,
        profile_rows,
        target_no_fit_lenses,
        target_text_mismatch,
        overlap,
        _text(selection.get("offer_text")) or business_text,
        goal_text,
    )
    return {
        "interests": interests,
        "recommendations": recommendations,
        "questions": questions[:2],
    }
