"""Normalize one frozen cohort report for every publication format.

The renderer must never improvise enterprise rows. Everything here is a
projection of fields that already exist in the report; absent values stay
absent instead of turning into zero or a representative company.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any
from urllib.parse import quote

from common import ROUTES, digest

UNKNOWN = "未披露"
NA = "不适用（N/A）"
MISSING = "—"

DIMENSION_LABELS = {
    "industry": "国标行业",
    "industry_l1": "行业门类",
    "industry_l2": "行业大类",
    "industry_l3": "行业中类",
    "size": "企业规模",
    "province": "注册省份",
    "city": "注册城市",
    "district": "注册区县",
    "region": "地域",
    "keywords": "业务关键词",
    "keyword": "业务关键词",
    "product": "产品/应用",
    "products": "产品/应用",
    "topic": "数据专题",
    "cohort": "客群",
    "cohort_key": "客群",
    "group": "分组",
    "user_group": "用户分组",
    "rule_group": "规则分群",
    "enterprise_type": "企业类型",
    "enterprise_classification": "企业分类（旷湖标签）",
    "found_year": "成立年份",
    "size_range": "人员数量（来源区间）",
    "headcount_band": "人员数量（来源区间）",
    "age_band": "成立年限",
    "qualification": "资质标记",
    "legal_form": "登记组织形式",
    "oper_status": "经营状态",
    "scale": "企业规模",
    "listed": "上市状态",
}

TOPIC_LABELS = {
    "base": "工商基础",
    "identity": "身份与名单",
    "supplement": "条件补全",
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
    "workforce": "用工招聘",
    "performance": "经营表现",
    "listed": "上市披露",
    "investment": "投资布局",
    "promotion": "推广触达",
    "website": "官网与域名",
    "trademark": "商标与品牌",
    "risk": "法律与经营风险",
}

OUTCOME_LABELS = {
    "matched": "已确权",
    "duplicate_row": "重复名单行",
    "ambiguous": "待确权（歧义）",
    "unmatched": "未匹配",
    "excluded": "已排除",
    "not_queried": "未查询（试运行/未授权）",
}

CANDIDATE_STATUS_LABELS = {
    "selected": "已选用",
    "unresolved": "待定",
    "rejected_unknown": "已排除（无法核实）",
}

GROUP_SOURCE_LABELS = {
    "user_group": "用户分组",
    "rule": "规则分群",
    "user": "用户标签",
}

CLAIM_LABELS = {
    "api_fact": "公开登记事实",
    "fact": "公开登记事实",
    "observed": "公开登记事实",
    "user_reported": "用户自报",
    "user_input": "用户自报",
    "rule": "规则判断",
    "model": "模型推断",
    "inference": "模型推断",
    "hypothesis": "待核假设",
}

EVIDENCE_STATUS_LABELS = {
    "observed": "已观测",
    "zero": "真实零",
    "not_disclosed": "未披露",
    "not_returned": "请求未返回",
    "not_applicable": "不适用（N/A）",
    "not_queried": "未查询",
    "truncated": "截断（部分覆盖）",
    "error": "取数或解析错误",
}

COVERAGE_STATE_LABELS = {
    "covered": "已覆盖",
    "empty": "无记录",
    "not_queried": "未查询",
    "not_applicable": "不适用（N/A）",
    "error": "错误",
}

MODEL_STATUS_LABELS = {
    "未运行": "未运行",
    "仅探索": "仅探索",
    "通过验证": "通过验证",
    "不采用": "不采用",
    "not_run": "未运行",
    "exploratory": "仅探索",
    "validated": "通过验证",
    "rejected": "不采用",
}

KEY_LABELS = {
    "mcp_server": "数据服务",
    "tools": "实际调用工具",
    "products": "实际使用数据产品",
    "snapshot_id": "结果快照",
    "run_key": "运行批次",
    "period": "观察期",
    "generated_at": "生成时间",
    "mode": "运行模式",
    "complete": "完整性",
    "quality_report": "数据质量",
    "sources": "来源明细",
    "goal": "业务目标",
    "business": "本次业务/产品",
    "definitions": "字段定义",
    "match_target": "匹配对象",
    "match_type": "匹配方式",
    "statistical_unit": "统计单位",
    "denominators": "分母定义",
    "limit": "局限",
    "stage": "报告阶段",
    "limitation": "局限",
    "limitations": "局限",
    "note": "说明",
    "notes": "说明",
    "match": "统计单位",
    "unit": "统计单位",
    "as_of": "资料时点",
    "list_label": "名单名称",
    "list_rows": "名单行数",
    "input_rows": "名单行数",
    "row_count": "名单行数",
    "user_group_count": "用户分组数",
    "rule_group_count": "规则分群数",
    "stage": "阶段",
    "enterprise_count": "企业数",
    "cohort_count": "客群数",
    "type": "报告类型",
    "taxonomy_version": "方法版本",
    "run_id": "运行 ID",
    "plan_id": "计划 ID",
    "snapshot": "结果快照",
    "coverage": "覆盖情况",
    "errors": "错误数",
    "warnings": "提示数",
    "counts": "计数",
    "total": "合计",
    "subjects": "主体数",
    "evidence": "证据数",
    "duplicates": "重复行数",
    "unresolved": "未解决行数",
    "data_scope": "数据范围",
    "valid_subjects": "有效独立主体",
    "unique_subjects": "独立主体",
    "excluded_subjects": "排除主体",
    "exclusion_reasons": "排除原因",
    "feature_count": "特征数",
    "input_rows": "输入行数",
    "mean_ari": "重采样平均 ARI",
    "rounds": "重采样轮数",
    "chosen_k": "选定群数 K",
    "silhouette": "轮廓系数",
    "max_clusters": "最大候选群数",
    "attempts": "尝试次数",
    "k_selection": "K 选择",
    "stability": "稳定性",
    "agreement_with_existing_industry": "与既有行业标签一致度",
    "agreement_note": "一致度说明",
    "cluster_sizes": "各群规模",
    "train": "训练集",
    "test": "留出/测试集",
    "holdout": "留出/测试集",
    "folds": "折数",
    "split": "切分方式",
    "baseline": "基线",
    "accuracy": "准确率",
    "precision": "精确率",
    "recall": "召回率",
    "f1": "F1",
    "macro_f1": "宏平均 F1",
    "pr_auc": "PR-AUC",
    "mae": "MAE",
    "rmse": "RMSE",
    "r2": "R²",
    "confusion": "混淆矩阵",
    "warnings": "警示",
    "limits": "适用限制",
    "preprocessing": "预处理",
    "noise_count": "未归群数",
    "noise_ratio": "未归群占比",
}

_PUBLIC_COPY_SUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"customer-cohort-profile-mcp-server", re.I), "公开企业画像数据服务"),
    (re.compile(r"[a-z0-9_-]+-mcp-server", re.I), "公开企业数据服务"),
    (re.compile(r"MCP\s*read_page\s*快照", re.I), "企业数据分页快照"),
    (re.compile(r"已下载\s*read_page\s*视图", re.I), "已采集企业画像视图"),
    (re.compile(r"MCP\s*portrait_read", re.I), "企业画像数据视图"),
    (re.compile(r"MCP\s*身份/候选快照", re.I), "公开主体身份/候选快照"),
    (re.compile(r"MCP\s*身份/候选视图", re.I), "冻结快照的身份/候选视图"),
    (re.compile(r"MCP\s*基础证据", re.I), "公开企业基础证据"),
    (re.compile(r"MCP\s*覆盖视图", re.I), "冻结快照的覆盖视图"),
    (re.compile(r"MCP\s*证据", re.I), "公开企业证据"),
    (re.compile(r"MCP\s*服务", re.I), "数据服务"),
    (re.compile(r"跨\s*MCP", re.I), "跨业务域"),
    (re.compile(r"单\s*MCP", re.I), "单业务域"),
    (re.compile(r"(?<![A-Za-z0-9_])MCP(?![A-Za-z0-9_])", re.I), "企业数据服务"),
    (re.compile(r"[a-z0-9_-]+-skill", re.I), "企业画像分析模块"),
    (re.compile(r"本\s*Skill|专项\s*Skill", re.I), "本分析报告"),
    (re.compile(r"--max-pages(?:\s+\d+)?", re.I), "分页深度配置"),
    (re.compile(r"待\s*AI\s*语义审校", re.I), ""),
    (re.compile(r"不能据此推断总体"), "仅基于已核查样本统计，未查企业不计入分母"),
    (re.compile(r"官网(?:、域名)?(?:与|或)推广触达"), "官网与推广记录"),
    (re.compile(r"线上触达"), "官网与线上推广"),
    (re.compile(r"推广触达"), "推广记录"),
    (re.compile(r"跨区精准触达"), "按地区联系"),
    (re.compile(r"低成本触达"), "联系"),
    (re.compile(r"触达"), "联系"),
    (re.compile(r"同赛道商贸与技术协同"), "同类产品的贸易与技术服务"),
    (re.compile(r"主赛道聚集度"), "主要业务分布"),
    (re.compile(r"主赛道核心客群"), "主要业务客群"),
    (re.compile(r"同赛道"), "同类业务"),
    (re.compile(r"(?:主赛道|主导赛道|核心赛道)"), "主要业务"),
    (re.compile(r"(?:业务赛道|细分赛道|工艺赛道)"), "细分业务"),
    (re.compile(r"赛道化"), "按细分业务整理"),
    (re.compile(r"该赛道"), "该类业务"),
    (re.compile(r"跨制造业、批发贸易与科技服务业共享同一核心产品/技术赛道，是找同类客群的主索引。"), "制造、贸易和技术服务企业涉及相近产品。筛选同类客户时，可先核对产品与具体经营角色。"),
    (re.compile(r"与历史已结记录的双轨分层效果"), "与历史已结记录的分类情况"),
    (re.compile(r"主战场定位"), "行业与地区分布"),
    (re.compile(r"体量锚点"), "企业规模"),
    (re.compile(r"存量客户复刻"), "筛选同类客户"),
    (re.compile(r"复刻"), "寻找同类企业"),
    (re.compile(r"可直接固化为潜客冷启动筛选的首道硬门槛"), "可用于同类客户初筛"),
    (re.compile(r"Lookalike 主筛选种子"), "同类企业的筛选条件"),
    (re.compile(r"风控洁净|风险已实质出清"), "本次记录待复核"),
    (re.compile(r"高共识基线"), "客户共同特征"),
    (re.compile(r"高共识体量"), "常见规模"),
    (re.compile(r"高共识"), "常见"),
    (re.compile(r"信用底盘"), "已核查的信用记录"),
    (re.compile(r"风险时效双轨分层"), "近期与历史风险分类"),
    (re.compile(r"风险时效双轨台账"), "近期与历史风险明细"),
    (re.compile(r"风险双轨台账"), "风险明细"),
    (re.compile(r"双轨拆分"), "分别统计"),
    (re.compile(r"按主力产业带优先排兵布阵，显著压缩单客联系成本"), "按行业和所在城市安排访谈"),
    (re.compile(r"共振"), "共同出现"),
    (re.compile(r"锚点"), "参考依据"),
    (re.compile(r"核心研判"), "分析要点"),
    (re.compile(r"抓手"), "核查重点"),
    (re.compile(r"提纯"), "按条件筛选"),
    (re.compile(r"接口返回的市场条目数"), "公开记录披露的海外市场条目数"),
    (re.compile(r"明细单类上限为接口披露前"), "明细单类上限为公开记录前"),
    (re.compile(r"公开接口(?:返回|不返回|不覆盖|原始)"), "公开记录"),
    (re.compile(r"上游接口"), "公开数据来源"),
)


def scrub_public_copy(text: str) -> str:
    """Replace internal engineering/protocol jargon with business-facing wording."""
    if not text:
        return ""
    out = str(text)
    for pattern, repl in _PUBLIC_COPY_SUBS:
        out = pattern.sub(lambda _m, r=repl: r, out)
    return out


_HL_TOKEN_RE = re.compile(
    r"(?P<tag>核心主力客群|主力客群|垂直协同客群|核心客群|高价值客群|核心样本|典型客群|重点客群|核心定位|头部客群|长尾客群|高优先|一类客户|二类客户)"
    r"|(?P<risk>高风险|风险集中|经营异常|失信被执行|严重不足|失真|误判|禁止|不应直接|不可外推|存在断点|需排除|未匹配)"
    r"|(?P<up>显著高于|明显高于|高度集中|高度重合|稳步上升|持续扩大|优先扩样|优先切入|核心支撑|明显集中|领先|核心优势|核心贡献)"
    r"|(?P<warn>部分覆盖|覆盖不足|待核实|边界|局限|仅探索|未通过验证|反例|异质|分散|长尾|样本偏小|未披露|未知)"
    r"|(?P<act>建议优先|建议先|优先验证|优先筛选|重点核实|分层跟进|按主赛道|扩样线索|下一步|排查并|重点跟进|优先复核)"
    r"|(?P<kw>客群定位|业务共性|业务相似度|主营业务|实体制造|生产加工|研发配套|产业链|技术能力|规模档位|区域集中|资质认证|招投标|专利|存量客户|相似客户)"
    r"|(?P<num>(?<![A-Za-z0-9_])\d[\d,]*(?:\.\d+)?(?:\s*(?:[%％]|家|项|件|条|个|类|人|年|亿元|万元|倍|分|种|对|行|批次))(?![A-Za-z0-9_]))"
)
_HTML_TAG_SPLIT_RE = re.compile(r"(<[^>]+>)")


def highlight_conclusion_html(escaped_html: str) -> str:
    """Apply 7-class semantic conclusion highlighting to already-escaped HTML."""
    if not escaped_html:
        return ""
    parts = _HTML_TAG_SPLIT_RE.split(escaped_html)
    out: list[str] = []
    for part in parts:
        if not part:
            continue
        if part.startswith("<") and part.endswith(">"):
            out.append(part)
            continue
        out.append(
            _HL_TOKEN_RE.sub(
                lambda m: f'<span class="hl-{m.lastgroup}">{m.group(0)}</span>',
                part,
            )
        )
    return "".join(out)


CONCLUSION_HIGHLIGHT_CSS = (
    ".hl-tag,.hl-num,.hl-kw,.hl-up,.hl-warn,.hl-risk,.hl-act{"
    "padding:0 3px;border-radius:3px;font-weight:700;"
    "-webkit-print-color-adjust:exact;print-color-adjust:exact}"
    ".hl-tag{background:#e6f0fa;color:#0f3a66}"
    ".hl-num{background:#eef4fb;color:#0c2d52;font-variant-numeric:tabular-nums}"
    ".hl-kw{background:#eef6f5;color:#0e5f5c}"
    ".hl-up{background:#e7f6ee;color:#0c6b3f}"
    ".hl-warn{background:#fef5e6;color:#93570b}"
    ".hl-risk{background:#fdecec;color:#9b1c1c}"
    ".hl-act{background:#f0ecfe;color:#4c2889}"
)

PRIVATE_KEYS = frozenset(
    {
        "local",
        "local_labels",
        "local_fields",
        "raw_local",
        "crm",
        "crm_fields",
        "contact",
        "contacts",
        "phone",
        "mobile",
        "email",
        "password",
        "token",
        "access_token",
        "api_key",
        "apikey",
        "secret",
        "authorization",
        "cookie",
    }
)


# --------------------------------------------------------------------------- #
# Primitive normalization
# --------------------------------------------------------------------------- #


def as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, Mapping):
        return [value]
    return [value]


def has_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return True


def plain_text(value: Any, default: str = "") -> str:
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
    if isinstance(value, (int,)):
        return str(value)
    if isinstance(value, Mapping):
        return "；".join(f"{key_label(k)}：{plain_text(v)}" for k, v in value.items() if not private_key(k) and has_value(v))
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return "、".join(plain_text(v) for v in value if has_value(v))
    return str(value)


def _na_like(value: str) -> bool:
    compact = value.strip().lower().replace(" ", "")
    return compact in {"n/a", "na", "n.a.", "不适用", "not_applicable", "notapplicable"}


def value_text(value: Any, *, unknown: str = UNKNOWN) -> str:
    """Display one factual value without collapsing distinct empty states."""
    if value is None:
        return unknown
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return unknown
        if _na_like(stripped):
            return NA
        return stripped
    if isinstance(value, float):
        if not math.isfinite(value):
            return unknown
        return f"{value:g}"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Mapping):
        return plain_text(value, unknown)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return "、".join(value_text(v, unknown=unknown) for v in value) or unknown
    return plain_text(value, unknown)


def number(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    if isinstance(value, str):
        candidate = value.strip().replace(",", "")
        if not candidate:
            return None
        try:
            parsed = float(candidate)
        except ValueError:
            return None
        if not math.isfinite(parsed):
            return None
        return int(parsed) if parsed.is_integer() else parsed
    return None


def count_value(value: Any) -> int | None:
    parsed = number(value)
    if parsed is None:
        return None
    if isinstance(parsed, float):
        if not parsed.is_integer():
            return None
        return int(parsed)
    return parsed


def count_text(value: Any) -> str:
    parsed = count_value(value)
    return UNKNOWN if parsed is None else str(parsed)


def ratio_number(numerator: Any, denominator: Any) -> float | None:
    top, bottom = number(numerator), number(denominator)
    if top is None or bottom is None or bottom <= 0:
        return None
    return top / bottom


def ratio_text(numerator: Any, denominator: Any) -> str:
    """A percentage only when both counts exist and the denominator is > 0."""
    top, bottom = number(numerator), number(denominator)
    if top is None or bottom is None:
        return "未披露"
    if bottom <= 0:
        return MISSING
    return f"{top / bottom * 100:.1f}%"


def comparison_rate(record: Mapping[str, Any], numerator_key: str, denominator_key: str) -> str:
    """Ratios for one comparison row, respecting unknown/non-applicable rows.

    H/N must not turn an unobserved or non-applicable value into "0%". When the
    value is 未披露/不适用 and K=0 there is no judgeable evidence, so all rates
    for that row stay at the explicit dash.
    """
    value = record.get("value")
    if count_value(record.get("K")) == 0 and value in {UNKNOWN, NA}:
        return MISSING
    if numerator_key == "H" and denominator_key == "N" and count_value(record.get("K")) == 0:
        return MISSING
    return ratio_text(record.get(numerator_key), record.get(denominator_key))


def dimension_label(key: Any) -> str:
    raw = plain_text(key)
    if "×" in raw:
        parts = [part.strip() for part in raw.split("×")]
        if len(parts) > 1:
            return " × ".join(DIMENSION_LABELS.get(part, part) for part in parts)
    if " x " in raw.lower():
        parts = [part.strip() for part in re.split(r"\s+x\s+", raw, flags=re.IGNORECASE)]
        if len(parts) > 1:
            return " × ".join(DIMENSION_LABELS.get(part, part) for part in parts)
    return DIMENSION_LABELS.get(raw, raw or UNKNOWN)


def topic_label(key: Any) -> str:
    raw = plain_text(key)
    return TOPIC_LABELS.get(raw, raw or UNKNOWN)


def product_name(product_id: Any, fallback: Any = None) -> str:
    raw = plain_text(product_id)
    route = ROUTES.get(raw) if raw else None
    if isinstance(route, Mapping):
        return plain_text(route.get("name")) or plain_text(fallback) or raw
    return plain_text(fallback) or raw


def outcome_label(value: Any) -> str:
    raw = plain_text(value)
    return OUTCOME_LABELS.get(raw, raw or UNKNOWN)


def candidate_status_label(value: Any) -> str:
    raw = plain_text(value)
    return CANDIDATE_STATUS_LABELS.get(raw, raw or UNKNOWN)


def group_source_label(value: Any) -> str:
    raw = plain_text(value)
    return GROUP_SOURCE_LABELS.get(raw, raw or UNKNOWN)


def resolution_status_label(value: Any) -> str:
    raw = plain_text(value)
    return {
        "matched": "已确权",
        "confirmed": "已确权",
        "resolved": "已确权",
        "duplicate": "重复行",
        "ambiguous": "待确权",
        "unresolved": "待确权",
        "unmatched": "未匹配",
        "excluded": "已排除",
    }.get(raw, raw or UNKNOWN)


def claim_label(value: Any) -> str:
    raw = plain_text(value)
    return CLAIM_LABELS.get(raw, raw or "业务判断")


def evidence_status_label(value: Any) -> str:
    raw = plain_text(value)
    return EVIDENCE_STATUS_LABELS.get(raw, raw or UNKNOWN)


def coverage_state_label(value: Any) -> str:
    raw = plain_text(value)
    return COVERAGE_STATE_LABELS.get(raw, raw or UNKNOWN)


def model_status_label(value: Any) -> str:
    raw = plain_text(value)
    return MODEL_STATUS_LABELS.get(raw, raw or UNKNOWN)


def period_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, Mapping):
        start = value.get("start_month") or value.get("start") or value.get("from")
        end = value.get("end_month") or value.get("end") or value.get("to")
        cutoff = value.get("observation_cutoff") or value.get("as_of")
        label = value.get("label") or value.get("name")
        if start or end:
            result = f"{plain_text(start) or '未注明'} 至 {plain_text(end) or '未注明'}"
            if cutoff:
                result += f"；资料截至 {plain_text(cutoff)}"
            return result
        if label:
            return plain_text(label)
        return "；".join(f"{key_label(k)}：{plain_text(v)}" for k, v in value.items() if has_value(v) and not private_key(k))
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return "；".join(period_text(v) for v in value if has_value(v))
    return plain_text(value)


def key_label(key: Any) -> str:
    raw = plain_text(key)
    return KEY_LABELS.get(raw, raw)


def private_key(key: Any) -> bool:
    lower = plain_text(key).lower()
    if not lower:
        return True
    if lower in PRIVATE_KEYS:
        return True
    if lower.startswith(("local_", "crm_", "_local")):
        return True
    if any(marker in lower for marker in ("token", "secret", "password", "authorization")):
        return True
    return False


def flatten_items(mapping: Any, *, depth: int = 0, max_depth: int = 3) -> list[tuple[str, str]]:
    """Turn metadata dictionaries into display pairs, keeping nested context."""
    result: list[tuple[str, str]] = []
    if not isinstance(mapping, Mapping):
        return result
    for key, value in mapping.items():
        if private_key(key):
            continue
        if not has_value(value):
            continue
        label = key_label(key)
        if plain_text(key) == "mode":
            result.append((label, mode_label(value)))
            continue
        if isinstance(value, Mapping):
            if plain_text(key) in {"period", "观察期", "business_time"}:
                result.append((label, period_text(value)))
                continue
            if depth >= max_depth:
                result.append((label, compact_json(value, limit=240)))
                continue
            nested = flatten_items(value, depth=depth + 1, max_depth=max_depth)
            if nested:
                for child_label, child_value in nested:
                    result.append((f"{label} · {child_label}", child_value))
            continue
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            rendered = []
            for item in value:
                if isinstance(item, Mapping):
                    rendered.append(compact_json(item, limit=160))
                else:
                    rendered.append(value_text(item))
            rendered = [item for item in rendered if item and item != UNKNOWN]
            if rendered:
                result.append((label, "、".join(rendered)))
            continue
        if isinstance(value, bool):
            result.append((label, "是" if value else "否"))
            continue
        result.append((label, value_text(value)))
    return result


def compact_json(value: Any, *, limit: int = 0) -> str:
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        encoded = plain_text(value)
    if limit and len(encoded) > limit:
        return encoded[: max(0, limit - 1)] + "…"
    return encoded


def evidence_ids(value: Any) -> list[str]:
    values: list[Any]
    if isinstance(value, str):
        raw = value.strip()
        if raw.startswith("[") and raw.endswith("]"):
            try:
                loaded = json.loads(raw)
            except ValueError:
                loaded = None
            values = as_list(loaded) if isinstance(loaded, list) else [raw]
        else:
            values = re.split(r"[,，、;；\s]+", raw)
    else:
        values = as_list(value)
    result: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = plain_text(item)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def unique_texts(values: Any) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in as_list(values):
        text = plain_text(item)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def anchor(value: Any, prefix: str = "e-") -> str:
    raw = plain_text(value)
    safe = re.sub(r"[^0-9A-Za-z_.:-]+", "-", raw).strip("-")
    if not safe:
        safe = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
    return prefix + safe


def url_fragment(value: Any) -> str:
    return quote(anchor(value), safe="-_.:")


def sentence_list(value: Any) -> list[str]:
    """Normalize strings / string lists / counterexample dicts for cards."""
    result: list[str] = []
    for item in as_list(value):
        if isinstance(item, Mapping):
            name = plain_text(item.get("enterprise_name") or item.get("subject_id") or item.get("cohort_key"))
            why = plain_text(item.get("why") or item.get("reason") or item.get("note") or item.get("description"))
            if name and why:
                result.append(f"{name}：{why}")
            elif name or why:
                result.append(name or why)
            continue
        text = value_text(item, unknown="")
        if text and text != UNKNOWN:
            result.append(text)
    return result


def display_datetime(value: Any) -> str:
    text = plain_text(value)
    if not text:
        return ""
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return f"{parsed.year}年{parsed.month:02d}月{parsed.day:02d}日 {parsed.hour:02d}:{parsed.minute:02d}"
    except (ValueError, OverflowError):
        try:
            parsed_date = date.fromisoformat(text[:10])
            return f"{parsed_date.year}年{parsed_date.month:02d}月{parsed_date.day:02d}日"
        except ValueError:
            return text


def mode_label(value: Any) -> str:
    raw = plain_text(value)
    if raw in {"dry-run", "dry_run", "dryrun", "dry"}:
        return "试运行"
    if raw == "live":
        return "实际取数"
    return raw or UNKNOWN


def complete_label(value: Any) -> str:
    if value is True:
        return "完整"
    if value is False:
        return "部分覆盖"
    return UNKNOWN


def safe_sort_key(value: Any) -> tuple[int, Any]:
    parsed = number(value)
    return (0, parsed) if parsed is not None else (1, plain_text(value))


# --------------------------------------------------------------------------- #
# Row projections
# --------------------------------------------------------------------------- #


def _record(value: Any) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def mapping_rows(core: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for item in as_list(core.get("mappings")):
        record = _record(item)
        if record is None:
            continue
        duplicate_target = record.get("duplicate_of_subject")
        duplicate_text = MISSING
        if isinstance(duplicate_target, str) and duplicate_target.strip():
            duplicate_text = f"重复于 {duplicate_target.strip()}"
        elif duplicate_target is True:
            duplicate_text = "重复行"
        counted = record.get("counted_in_N")
        rows.append(
            {
                "row_id": plain_text(record.get("row_id")),
                "source_row_number": count_value(record.get("source_row_number")),
                "enterprise_name": plain_text(record.get("enterprise_name")),
                "social_credit_code": plain_text(record.get("social_credit_code")),
                "outcome": outcome_label(record.get("outcome") or record.get("mapping_status")),
                "mapping_status": plain_text(record.get("mapping_status")),
                "subject_id": plain_text(record.get("subject_id")),
                "counted_in_N": "是" if counted is True else ("否" if counted is False else UNKNOWN),
                "duplicate": duplicate_text,
                "match_basis": plain_text(record.get("match_basis")),
                "reason": plain_text(record.get("reason")) or MISSING,
                "reason_display": plain_text(record.get("reason")) or duplicate_text if duplicate_text != MISSING else (plain_text(record.get("reason")) or MISSING),
                "candidate_ids": unique_texts(record.get("candidate_ids")),
                "evidence_ids": evidence_ids(record.get("evidence_ids")),
                "input_text": (
                    (
                        plain_text(record.get("enterprise_name"))
                        + (
                            f"（{plain_text(record.get('social_credit_code'))}）"
                            if plain_text(record.get("social_credit_code"))
                            else ""
                        )
                    )
                    or plain_text(record.get("social_credit_code"))
                    or MISSING
                ),
                "_raw_outcome": plain_text(record.get("outcome")),
            }
        )
    return rows


def candidate_rows(core: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for item in as_list(core.get("candidates")):
        record = _record(item)
        if record is None:
            continue
        rows.append(
            {
                "candidate_id": plain_text(record.get("candidate_id")),
                "candidate_name": plain_text(
                    record.get("candidate_name") or record.get("enterprise_name")
                ),
                "row_id": plain_text(record.get("row_id")),
                "credit_code": plain_text(record.get("credit_code") or record.get("social_credit_code")),
                "match_basis": plain_text(record.get("match_basis")),
                "status": candidate_status_label(record.get("status")),
                "reason": plain_text(record.get("match_reason") or record.get("reason")),
                "evidence_ids": evidence_ids(record.get("evidence_ids")),
            }
        )
    return rows


def profile_rows(core: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for item in as_list(core.get("profiles")):
        record = _record(item)
        if record is None:
            continue
        levels = [
            plain_text(record.get(key))
            for key in ("industry_l1", "industry_l2", "industry_l3")
            if has_value(record.get(key))
        ]
        industry = plain_text(record.get("industry")) or " › ".join(dict.fromkeys(levels))
        rows.append(
            {
                "subject_id": plain_text(record.get("subject_id")),
                "enterprise_name": plain_text(record.get("enterprise_name")),
                "social_credit_code": plain_text(record.get("social_credit_code")),
                "industry": industry or UNKNOWN,
                "size": value_text(record.get("size")),
                "headcount_band": value_text(record.get("headcount_band")),
                "province": value_text(record.get("province")),
                "city": value_text(record.get("city")),
                "district": value_text(record.get("district")),
                "location": " · ".join(
                    item
                    for item in (
                        value_text(record.get("province"), unknown=""),
                        value_text(record.get("city"), unknown=""),
                        value_text(record.get("district"), unknown=""),
                    )
                    if item
                )
                or UNKNOWN,
                "keywords": unique_texts(record.get("keywords")),
                "group_id": plain_text(record.get("group_id")),
                "user_groups": unique_texts(record.get("user_groups") or record.get("user_group")),
                "rule_groups": unique_texts(record.get("rule_groups") or record.get("rule_group")),
                "groups_display": "；".join(
                    part
                    for part in (
                        "用户：" + "、".join(unique_texts(record.get("user_groups") or record.get("user_group")))
                        if unique_texts(record.get("user_groups") or record.get("user_group"))
                        else "",
                        "规则：" + "、".join(unique_texts(record.get("rule_groups") or record.get("rule_group")))
                        if unique_texts(record.get("rule_groups") or record.get("rule_group"))
                        else "",
                    )
                    if part
                ),
                "source_row_ids": unique_texts(record.get("source_row_ids")),
                "resolution_status": resolution_status_label(record.get("resolution_status")),
                "as_of": plain_text(record.get("as_of")),
                "evidence_count": count_value(record.get("evidence_count")),
                "evidence_ids": evidence_ids(record.get("evidence_ids")),
                "found_time": value_text(record.get("found_time"), unknown=""),
                "legal_form": value_text(record.get("legal_form"), unknown=""),
                "enterprise_type": value_text(record.get("enterprise_type"), unknown=""),
                "oper_status": value_text(record.get("oper_status"), unknown=""),
                "enterprise_classification": value_text(record.get("enterprise_classification"), unknown=""),
            }
        )
    return rows


def member_rows(core: Mapping[str, Any], profiles: Sequence[Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    names = {row["subject_id"]: row["enterprise_name"] for row in profiles or [] if row.get("subject_id")}
    rows = []
    for item in as_list(core.get("members")):
        record = _record(item)
        if record is None:
            continue
        subject_id = plain_text(record.get("subject_id"))
        rows.append(
            {
                "cohort_key": plain_text(record.get("cohort_key")),
                "subject_id": subject_id,
                "enterprise_name": names.get(subject_id, ""),
                "source": group_source_label(record.get("source")),
                "cohort_source_label": plain_text(record.get("cohort_source_label")),
                "evidence_ids": evidence_ids(record.get("evidence_ids")),
            }
        )
    return rows


def cohort_rows(
    core: Mapping[str, Any],
    profiles: Sequence[Mapping[str, Any]] | None = None,
    members: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    names = {row["subject_id"]: row["enterprise_name"] for row in profiles or [] if row.get("subject_id")}
    member_subjects: dict[str, list[str]] = {}
    for member in members or []:
        member_subjects.setdefault(member["cohort_key"], []).append(member["subject_id"])
    rows = []
    for item in as_list(core.get("cohorts")):
        record = _record(item)
        if record is None:
            continue
        key = plain_text(record.get("cohort_key"))
        subject_ids = unique_texts(record.get("subject_ids")) or unique_texts(member_subjects.get(key))
        representatives = unique_texts(record.get("representative_subject_ids"))
        rows.append(
            {
                "cohort_key": key,
                "title": plain_text(record.get("title")),
                "subject_ids": subject_ids,
                "N": count_value(record.get("N")) if count_value(record.get("N")) is not None else len(subject_ids),
                "subject_count": len(subject_ids),
                "source": group_source_label(record.get("source")),
                "description": plain_text(record.get("description")),
                "rule": plain_text(record.get("rule")),
                "differences": sentence_list(record.get("differences")),
                "counterexamples": sentence_list(record.get("counterexamples")),
                "questions": sentence_list(record.get("questions")),
                "coverage_note": plain_text(record.get("coverage_note")),
                "evidence_ids": evidence_ids(record.get("evidence_ids")),
                "representatives": [
                    {"subject_id": sid, "enterprise_name": names.get(sid, "")}
                    for sid in representatives
                ],
                "representative_names": [names.get(sid, "") or sid for sid in representatives],
            }
        )
    return rows


def _comparison_record(record: Mapping[str, Any]) -> dict[str, Any]:
    dimension_raw = plain_text(record.get("dimension"))
    return {
        "cohort_key": plain_text(record.get("cohort_key")),
        "dimension": dimension_label(dimension_raw),
        "dimension_raw": dimension_raw,
        "value": value_text(record.get("value")),
        "N": count_value(record.get("N")),
        "A": count_value(record.get("A")),
        "K": count_value(record.get("K")),
        "H": count_value(record.get("H")),
        "unknown_count": count_value(record.get("unknown_count")),
        "period": period_text(record.get("period")),
        "source_fields": unique_texts(record.get("source_fields")),
        "note": plain_text(record.get("note")),
    }


def distribution_rows(core: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [_comparison_record(record) for record in (as_list(core.get("distributions"))) if isinstance(record, Mapping)]


def cross_rows(core: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [_comparison_record(record) for record in (as_list(core.get("crosses"))) if isinstance(record, Mapping)]


def topic_rows(core: Mapping[str, Any], profiles: Sequence[Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    names = {row["subject_id"]: row["enterprise_name"] for row in profiles or [] if row.get("subject_id")}
    rows = []
    for item in as_list(core.get("topics")):
        record = _record(item)
        if record is None:
            continue
        subject_id = plain_text(record.get("subject_id"))
        kind = plain_text(record.get("row_kind"))
        kind_label = {"summary": "汇总", "subject": "企业明细", "product": "产品明细"}.get(kind, kind)
        value = record.get("value")
        cohort_key = plain_text(record.get("cohort_key"))
        if not cohort_key:
            cohort_key = "全部名单" if kind in {"summary", "product", ""} else MISSING
        rows.append(
            {
                "row_kind": kind,
                "row_kind_label": kind_label,
                "cohort_key": cohort_key,
                "topic": topic_label(record.get("topic")),
                "topic_raw": plain_text(record.get("topic")),
                "subject_id": subject_id,
                "enterprise_name": names.get(subject_id, ""),
                "product_id": plain_text(record.get("product_id")),
                "product_name": product_name(record.get("product_id"), record.get("product_name")),
                "metric": plain_text(record.get("metric")),
                "value": value_text(value),
                "unit": plain_text(record.get("unit")),
                "period": period_text(record.get("period")),
                "N": count_value(record.get("N")),
                "A": count_value(record.get("A")),
                "K": count_value(record.get("K")),
                "H": count_value(record.get("H")),
                "denominator": value_text(record.get("denominator"), unknown=""),
                "source_field": plain_text(record.get("source_field")),
                "evidence_ids": evidence_ids(record.get("evidence_ids")),
                "note": plain_text(record.get("note")),
                "_value_raw": value,
            }
        )
    return rows


def evidence_rows(core: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for item in as_list(core.get("evidence")):
        record = _record(item)
        if record is None:
            continue
        raw_value = record.get("raw_value")
        rows.append(
            {
                "evidence_id": plain_text(record.get("evidence_id")),
                "subject_id": plain_text(record.get("subject_id") or record.get("entity_id")),
                "enterprise_name": plain_text(record.get("enterprise_name")),
                "topic": topic_label(record.get("topic")),
                "topic_raw": plain_text(record.get("topic")),
                "product_id": plain_text(record.get("product_id")),
                "product_name": product_name(record.get("product_id"), record.get("product_name")),
                "source_field": plain_text(record.get("source_field")),
                "source_record_id": plain_text(record.get("source_record_id")),
                "display_value": value_text(record.get("display_value")),
                "raw_value": compact_json(raw_value, limit=600) if has_value(raw_value) else "",
                "unit": plain_text(record.get("unit")),
                "status": evidence_status_label(record.get("status")),
                "period": period_text(record.get("business_time")) or plain_text(record.get("business_time")),
                "acquired_at": plain_text(record.get("acquired_at")),
                "quality_flags": unique_texts(record.get("quality_flags")),
                "note": plain_text(record.get("note")),
                "_raw": dict(record),
            }
        )
    return rows


COVERAGE_COLUMNS = (
    "coverage_id",
    "subject_id",
    "product_id",
    "topic",
    "state",
    "record_count",
    "denominator_eligible",
    "reason",
)


def coverage_rows(core: Mapping[str, Any], profiles: Sequence[Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    names = {row["subject_id"]: row["enterprise_name"] for row in profiles or [] if row.get("subject_id")}
    rows = []
    for item in as_list(core.get("coverage")):
        record = _record(item)
        if record is None:
            continue
        subject_id = plain_text(record.get("subject_id"))
        normal = {
            "coverage_id": plain_text(record.get("coverage_id")),
            "subject_id": subject_id,
            "enterprise_name": names.get(subject_id, ""),
            "product_id": plain_text(record.get("product_id")),
            "product_name": product_name(record.get("product_id")),
            "topic": topic_label(record.get("topic")),
            "state": coverage_state_label(record.get("state")),
            "record_count": count_value(record.get("record_count")),
            "denominator_eligible": "是" if record.get("denominator_eligible") is True else ("否" if record.get("denominator_eligible") is False else UNKNOWN),
            "reason": plain_text(record.get("reason")),
            "_raw": dict(record),
        }
        rows.append(normal)
    return rows


def _gate_text(gates: Any) -> str:
    parts = []
    for item in as_list(gates):
        if not isinstance(item, Mapping):
            continue
        name = plain_text(item.get("name") or item.get("gate"))
        required = value_text(item.get("required"), unknown="")
        observed = value_text(item.get("observed"), unknown="")
        passed = item.get("passed")
        state = "通过" if passed is True else ("未通过" if passed is False else "未判定")
        text = f"{name or '门槛'}：{observed or '未披露'}（要求 {required or '未注明'}；{state}）"
        if has_value(item.get("note")):
            text += f"；{plain_text(item.get('note'))}"
        parts.append(text)
    return "；".join(parts)


def _cluster_summary(clusters: Any) -> str:
    parts = []
    for item in as_list(clusters):
        if not isinstance(item, Mapping):
            continue
        parts.append(
            f"{plain_text(item.get('cluster_id') or item.get('model_label') or '群')}："
            f"{count_text(item.get('size'))} 家"
            + (f"（占比 {value_text(item.get('share'), unknown='')}）" if has_value(item.get("share")) else "")
        )
    return "；".join(parts)


def model_rows(core: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for item in as_list(core.get("models")):
        record = _record(item)
        if record is None:
            continue
        validation = record.get("validation")
        validation_pairs = flatten_items(validation, max_depth=2) if isinstance(validation, Mapping) else []
        validation_text = "；".join(f"{label}：{value}" for label, value in validation_pairs)
        if not validation_text and has_value(validation):
            validation_text = compact_json(validation, limit=700)
        normal = {
            "status": model_status_label(record.get("status")),
            "raw_status": plain_text(record.get("status")),
            "task": plain_text(record.get("task")),
            "method": plain_text(record.get("method") or record.get("method_label")),
            "reason": plain_text(record.get("reason") or record.get("note")),
            "target": value_text(record.get("target"), unknown=""),
            "sample": value_text(record.get("sample"), unknown=""),
            "holdout": value_text(record.get("holdout"), unknown=""),
            "metrics": plain_text(record.get("metrics") or record.get("evaluation")),
            "validation": validation_text,
            "warnings": "；".join(unique_texts(record.get("warnings"))),
            "limits": "；".join(unique_texts(record.get("limits"))),
            "gates": _gate_text(record.get("gates")),
            "clusters": _cluster_summary(record.get("clusters")),
            "stability": plain_text(record.get("stability")),
            "stable": record.get("stable"),
            "adoptable": record.get("adoptable"),
            "assignments": as_list(record.get("assignments")),
            "_raw": dict(record),
        }
        rows.append(normal)
    return rows


def recommendation_rows(core: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for item in as_list(core.get("recommendations")):
        record = _record(item)
        if record is None:
            continue
        subject_ids = unique_texts(record.get("subject_ids"))
        product_ids = unique_texts(record.get("product_ids"))
        rows.append(
            {
                "cohort_key": plain_text(record.get("cohort_key")),
                "topic": topic_label(record.get("topic")),
                "topic_raw": plain_text(record.get("topic")),
                "question": plain_text(record.get("question")),
                "reason": plain_text(record.get("reason")),
                "subject_ids": subject_ids,
                "subject_count": len(subject_ids),
                "product_ids": product_ids,
                "product_names": [product_name(pid) for pid in product_ids],
            }
        )
    return rows


def discovery_pattern_rows(core: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Existing-evidence patterns; never predictive findings or query requests."""
    discovery = as_mapping(core.get("dimension_discovery"))
    rows = []
    for item in as_list(discovery.get("patterns")):
        record = _record(item)
        if record is None:
            continue
        title = plain_text(record.get("title"))
        finding = plain_text(record.get("finding") or record.get("statement") or record.get("observation"))
        question = plain_text(record.get("question"))
        if not any((title, finding, question)):
            continue
        subject_ids = unique_texts(record.get("subject_ids"))
        rows.append(
            {
                "title": title,
                "H": count_value(record.get("H")),
                "K": count_value(record.get("K")),
                "N": count_value(record.get("N")),
                "subject_ids": subject_ids,
                "subject_count": len(subject_ids),
                "subject_labels": [],
                "evidence_ids": evidence_ids(record.get("evidence_ids")),
                "finding": finding,
                "question": question,
                "limit": plain_text(record.get("limit") or record.get("limitation")),
            }
        )
    return rows


def discovery_question_rows(core: Mapping[str, Any]) -> list[str]:
    discovery = as_mapping(core.get("dimension_discovery"))
    rows: list[str] = []
    for item in as_list(discovery.get("questions")):
        text = plain_text(item.get("question") or item.get("text")) if isinstance(item, Mapping) else plain_text(item)
        if text and text not in rows:
            rows.append(text)
    return rows


def insight_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for item in as_list(report.get("insights")):
        record = _record(item)
        if record is None:
            continue
        title = plain_text(record.get("title") or record.get("feature") or record.get("label"))
        finding = plain_text(record.get("finding") or record.get("evidence") or record.get("statement"))
        interpretation = plain_text(record.get("interpretation") or record.get("implication"))
        rows.append(
            {
                "title": title,
                "finding": finding,
                "interpretation": interpretation,
                "cohort_key": plain_text(record.get("cohort_key")),
                "claim_type": claim_label(record.get("claim_type")),
                "evidence_ids": evidence_ids(record.get("evidence_ids")),
                "counterexample": "；".join(sentence_list(record.get("counterexample") or record.get("counterexamples"))),
                "limitation": "；".join(sentence_list(record.get("limitation") or record.get("limitations"))),
            }
        )
    return rows


def metric_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for item in as_list(report.get("metrics")):
        record = _record(item)
        if record is None:
            continue
        rows.append(
            {
                "label": plain_text(record.get("label") or record.get("name")),
                "value": value_text(record.get("value")),
                "unit": plain_text(record.get("unit")),
                "note": plain_text(record.get("note")),
                "denominator": plain_text(record.get("denominator")),
                "_value_raw": record.get("value"),
            }
        )
    return rows


# --------------------------------------------------------------------------- #
# Baseline portrait (the three questions)
# --------------------------------------------------------------------------- #

BASE_PORTRAIT_TITLES = {
    "who": "我的客户是谁",
    "features": "我的客户有什么特征",
    "where": "我的客户在哪里",
}
BASE_PORTRAIT_ORDER = ("who", "features", "where")

# These are user/rule/model groupings and data-product topics, never facts
# about the customer base. A legacy enriched freeze may still carry them; the
# baseline publication must not turn them into a customer answer.
BASE_PORTRAIT_EXCLUDED = {
    "user_group",
    "rule_group",
    "group",
    "cohort",
    "cohort_key",
    "topic",
    "product",
    "products",
    "model",
    "model_group",
}


def _text_list(value: Any) -> list[str]:
    result: list[str] = []
    for item in as_list(value):
        text = plain_text(item) if not isinstance(item, Mapping) else ""
        if text and text not in result:
            result.append(text)
    return result


def base_portrait_rows(core: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Project ``core_analysis.base_portrait`` without inventing questions.

    The non-empty list is the publication switch. The key is absent or empty
    on deep/legacy freezes because the baseline branch did not run. Only a
    non-empty overview list with at least one recognized question may switch
    the renderer; missing questions are filled as truthful empty states rather
    than falling back to the deep layout.
    """
    raw = core.get("base_portrait")
    if not isinstance(raw, list) or not raw:
        return []
    provided: dict[str, dict[str, Any]] = {}
    for item in raw:
        record = _record(item)
        if record is None:
            continue
        key = plain_text(record.get("key")).strip().lower()
        if key not in BASE_PORTRAIT_TITLES:
            title = plain_text(record.get("title")).strip()
            key = next((name for name, label in BASE_PORTRAIT_TITLES.items() if label == title), "")
        if not key or key in provided:
            continue
        provided[key] = {
            "key": key,
            "title": BASE_PORTRAIT_TITLES[key],
            "summary": plain_text(record.get("summary")),
            "dimensions": _text_list(record.get("dimensions")),
            "cross_dimensions": _text_list(record.get("cross_dimensions")),
        }
    if not provided:
        # A stray list on an older freeze is not a baseline publication.
        return []
    return [
        provided.get(key)
        or {
            "key": key,
            "title": BASE_PORTRAIT_TITLES[key],
            "summary": "",
            "dimensions": [],
            "cross_dimensions": [],
        }
        for key in BASE_PORTRAIT_ORDER
    ]


def _cross_parts(raw: Any) -> list[str]:
    text = plain_text(raw).strip()
    if not text:
        return []
    text = re.sub(r"\s*[xX×]\s*", "×", text)
    return [part.strip() for part in text.split("×") if part.strip()]


def cross_dimension_key(raw: Any) -> str:
    """Order-insensitive key for an actual intersection dimension."""
    parts = _cross_parts(raw)
    return "×".join(sorted(parts)) if parts else ""


BASELINE_DIMENSION_LABELS = {
    "size": "规模档位（大中小微）",
    "enterprise_type": "登记类型（明细）",
    "legal_form": "登记组织形式",
    "district": "注册区县（按城市限定）",
}
BASELINE_CROSS_LABELS = {
    "city×industry_l2": "注册城市 × 行业大类",
    "city×district": "注册城市 × 区县",
}


def baseline_dimension_label(raw: Any) -> str:
    """Human label for a baseline fact without exposing raw field codes."""
    parts = _cross_parts(raw)
    if len(parts) > 1:
        key = "×".join(sorted(parts))
        if key in BASELINE_CROSS_LABELS:
            return BASELINE_CROSS_LABELS[key]
        return " × ".join(BASELINE_DIMENSION_LABELS.get(part, DIMENSION_LABELS.get(part, part)) for part in parts)
    key = plain_text(raw).strip()
    return BASELINE_DIMENSION_LABELS.get(key, DIMENSION_LABELS.get(key, key or UNKNOWN))


def base_portrait_dimension_allowed(raw: Any) -> bool:
    parts = _cross_parts(raw)
    if not parts:
        return False
    return not any(part.lower() in BASE_PORTRAIT_EXCLUDED for part in parts)


# --------------------------------------------------------------------------- #
# Visual portrait panels (the revision after the three-question baseline)
# --------------------------------------------------------------------------- #

PORTRAIT_PANEL_SECTIONS = BASE_PORTRAIT_ORDER
PORTRAIT_RELATION_LABELS = {
    "rank": "排序",
    "composition": "构成",
    "series": "时间序列",
    "paired": "成对关系",
    "rates": "比例",
    "matrix": "交叉矩阵",
    "table": "记录对照",
}

_PANEL_ROW_NUMBERS = ("value", "x", "y", "denom", "term_total", "sector_known", "column_total")
_PANEL_ROW_TEXTS = ("label", "column", "sector", "term", "unit", "note")


def portrait_panel_rows(core: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Project ``core_analysis.portrait_panels`` without re-counting.

    The analysis layer owns every count and every denominator. The renderer
    only normalizes types, keeps unknown row fields for the audit workbook and
    never turns an absent observation into a zero.
    """
    raw = core.get("portrait_panels")
    if not isinstance(raw, list):
        return []
    panels: list[dict[str, Any]] = []
    for item in raw:
        record = _record(item)
        if record is None:
            continue
        rows: list[dict[str, Any]] = []
        for row_item in as_list(record.get("rows")):
            row = _record(row_item)
            if row is None:
                continue
            normalized = dict(row)
            for key in _PANEL_ROW_NUMBERS:
                if key in normalized:
                    normalized[key] = number(normalized.get(key))
            for key in _PANEL_ROW_TEXTS:
                if key in normalized:
                    normalized[key] = plain_text(normalized.get(key))
            rows.append(normalized)
        section = plain_text(record.get("section")).strip().lower()
        relation = plain_text(record.get("relation")).strip().lower()
        panel = {
            "key": plain_text(record.get("key")).strip(),
            "section": section,
            "section_label": BASE_PORTRAIT_TITLES.get(section, section),
            "relation": relation,
            "relation_label": PORTRAIT_RELATION_LABELS.get(relation, relation),
            "title": plain_text(record.get("title")),
            "summary": plain_text(record.get("summary")),
            "source": plain_text(record.get("source")),
            "limit": plain_text(record.get("limit")),
            "known": count_value(record.get("known")),
            "total": count_value(record.get("total")),
            "x_label": plain_text(record.get("x_label")),
            "y_label": plain_text(record.get("y_label")),
            "rows": rows,
            "_raw": dict(record),
        }
        # The chart planner also reads optional analysis metadata such as
        # ``multi``, ``exclusive``, ``min_denom``, ``top_n`` and ``y_scale``.
        # Keep those keys rather than making the renderer re-infer semantics.
        for key, value in record.items():
            if key not in panel and key != "rows":
                panel[key] = value
        panels.append(panel)
    return panels


def _base_facts(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    all_rows = list(rows)
    known = [
        row
        for row in all_rows
        if row.get("H") is not None
        and row.get("value") not in {UNKNOWN, NA, ""}
        and plain_text(row.get("value"))
    ]
    known.sort(
        key=lambda row: (
            -int(row.get("H") or 0),
            -int(row.get("K") or 0),
            plain_text(row.get("value")),
        )
    )
    N = max([int(row.get("N") or 0) for row in all_rows] or [0])
    K = max([int(row.get("K") or 0) for row in all_rows if row.get("K") is not None] or [0])
    unknown = max([int(row.get("unknown_count") or 0) for row in all_rows] or [0])
    if not unknown and N >= K:
        unknown = N - K
    return {
        "rows": known,
        "N": N or None,
        "K": K or None,
        "unknown": unknown,
        "total_values": len(known),
    }


# --------------------------------------------------------------------------- #
# One immutable view of the report
# --------------------------------------------------------------------------- #


class ReportView:
    """A read-only, format-neutral projection of the frozen report."""

    def __init__(self, report: Mapping[str, Any]):
        self.report = dict(report) if isinstance(report, Mapping) else {}
        self.core = as_mapping(self.report.get("core_analysis"))
        self.subject = as_mapping(self.report.get("subject"))
        self.caliber = as_mapping(self.report.get("caliber"))
        self.source = as_mapping(self.report.get("data_source"))
        self.abstract = plain_text(self.report.get("abstract"))
        self.summary = plain_text(self.report.get("summary"))
        self.executive = sentence_list(self.report.get("executive_summary"))
        self.title = plain_text(self.report.get("title")) or "存量客户群体全景画像报告"
        self.report_type = plain_text(self.report.get("report_type"))

        self.metrics = metric_rows(self.report)
        self.mappings = mapping_rows(self.core)
        self.candidates = candidate_rows(self.core)
        self.profiles = profile_rows(self.core)
        self.members = member_rows(self.core, self.profiles)
        self.cohorts = cohort_rows(self.core, self.profiles, self.members)
        self.distributions = distribution_rows(self.core)
        self.crosses = cross_rows(self.core)
        self.topics = topic_rows(self.core, self.profiles)
        self.evidence = evidence_rows(self.core)
        self.coverage = coverage_rows(self.core, self.profiles)
        self.models = model_rows(self.core)
        self.recommendations = recommendation_rows(self.core)
        self.discovery_patterns = discovery_pattern_rows(self.core)
        self.discovery_questions = discovery_question_rows(self.core)
        self.insights = insight_rows(self.report)
        self.base_portrait = base_portrait_rows(self.core)
        self.has_base_portrait = bool(self.base_portrait)
        self.portrait_panels = portrait_panel_rows(self.core)
        # The key's presence is the publication switch: an empty list is the
        # truthful dry-run/empty state of the newer overview, not a fallback
        # to the historical table wall or to the deep report.
        self.has_portrait_panels = isinstance(self.core.get("portrait_panels"), list)
        self.portrait_panels_by_section = {
            section: [panel for panel in self.portrait_panels if panel["section"] == section]
            for section in PORTRAIT_PANEL_SECTIONS
        }
        raw_questions = self.core.get("overview_questions")
        self.overview_questions: list[dict[str, Any]] | None = None
        if isinstance(raw_questions, list):
            by_key = {panel["key"]: panel for panel in self.portrait_panels}
            self.overview_questions = []
            seen = set()
            for item in raw_questions:
                row = _record(item)
                if not row:
                    continue
                key = plain_text(row.get("key"))
                title = plain_text(row.get("title"))
                if not re.fullmatch(r"[a-z][a-z0-9-]*", key) or key in seen or not title:
                    continue
                panels = [by_key[ref] for ref in _text_list(row.get("panels"))
                          if ref in by_key and by_key[ref]["rows"]]
                if panels:
                    seen.add(key)
                    self.overview_questions.append(dict(key=key, title=title, panels=panels))

        self.profile_by_subject = {row["subject_id"]: row for row in self.profiles if row["subject_id"]}
        for pattern in self.discovery_patterns:
            pattern["subject_labels"] = [
                (
                    f"{self.profile_by_subject[subject_id]['enterprise_name']}（{subject_id}）"
                    if self.profile_by_subject.get(subject_id, {}).get("enterprise_name")
                    else subject_id
                )
                for subject_id in pattern["subject_ids"]
            ]
        self.evidence_by_id = {row["evidence_id"]: row for row in self.evidence if row["evidence_id"]}
        self.model_assignments = self.model_assignment_rows()
        self.cohort_crosses = [row for row in self.crosses if row["cohort_key"]]
        self.other_crosses = [row for row in self.crosses if not row["cohort_key"]]
        self.topic_summary = [row for row in self.topics if row["row_kind"] in {"summary", "product"}]
        self.topic_details = [row for row in self.topics if row["row_kind"] not in {"summary", "product"}]

        self.generated_at = plain_text(self.source.get("generated_at") or self.subject.get("as_of"))
        self.generated_display = display_datetime(self.generated_at)
        self.mode = plain_text(self.subject.get("mode") or self.source.get("mode"))
        self.is_dry_run = self.mode in {"dry-run", "dry_run", "dry", "dryrun"}
        self.complete = self.source.get("complete", self.subject.get("complete"))
        self.period = period_text(self.source.get("period") or self.subject.get("period"))
        self.business = plain_text(
            self.subject.get("business") or self.caliber.get("business") or self.subject.get("goal")
        )
        self.goal = plain_text(self.subject.get("goal") or self.caliber.get("goal"))
        self.list_label = plain_text(
            self.subject.get("list_label") or self.caliber.get("list_label") or self.caliber.get("list_name")
        )
        self.snapshot_id = plain_text(self.source.get("snapshot_id") or self.subject.get("snapshot_id"))
        self.run_key = plain_text(self.source.get("run_key") or self.subject.get("run_key"))
        try:
            self.digest = digest(self.report)
        except (TypeError, ValueError):
            self.digest = "未计算（报告含非 JSON 数值）"

        self.input_rows = len(self.mappings)
        self.confirmed_subjects = len(self.profile_by_subject)
        self.mapped_rows = sum(1 for row in self.mappings if row["_raw_outcome"] == "matched" or row["subject_id"])
        self.duplicate_rows = sum(1 for row in self.mappings if row["_raw_outcome"] == "duplicate_row")
        self.unresolved_rows = sum(1 for row in self.mappings if row["_raw_outcome"] in {"ambiguous", "unmatched"})
        self.counted_rows = sum(1 for row in self.mappings if row["counted_in_N"] == "是")

        self.has_mappings = bool(self.mappings)
        self.has_profiles = bool(self.profiles)
        self.has_cohorts = bool(self.cohorts)
        self.has_distributions = bool(self.distributions)
        self.has_crosses = bool(self.crosses)
        self.has_topics = bool(self.topics)
        self.has_evidence = bool(self.evidence)
        self.has_coverage = bool(self.coverage)
        self.has_models = bool(self.models)
        self.has_insights = bool(self.insights)
        self.has_recommendations = bool(self.recommendations)
        self.has_discovery = bool(self.discovery_patterns or self.discovery_questions)
        self.has_metrics = bool(self.metrics)
        self.has_any_data = any(
            (
                self.has_mappings,
                bool(self.candidates),
                self.has_profiles,
                bool(self.members),
                self.has_cohorts,
                self.has_distributions,
                self.has_crosses,
                self.has_topics,
                self.has_evidence,
                self.has_coverage,
                self.has_models,
                self.has_insights,
                self.has_recommendations,
                self.has_discovery,
                self.has_metrics,
            )
        )
        self.has_portrait = any(
            (self.has_profiles, self.has_distributions, self.has_cohorts, self.has_topics)
        )

    def evidence_links(self, values: Any) -> list[tuple[str, bool]]:
        result = []
        for evidence_id in evidence_ids(values):
            result.append((evidence_id, evidence_id in self.evidence_by_id))
        return result

    def portrait_dimension(self, raw: Any) -> dict[str, Any]:
        """Normalized counts for one baseline dimension, never re-counted."""
        key = plain_text(raw).strip()
        rows = [
            row
            for row in self.distributions
            if row["dimension_raw"] == key and not row["cohort_key"]
        ]
        return {
            "raw": key,
            "label": baseline_dimension_label(key),
            **_base_facts(rows),
        }

    def portrait_cross(self, raw: Any) -> dict[str, Any]:
        """Normalized counts for one actual intersection, never fabricated."""
        key = cross_dimension_key(raw)
        rows = [
            row
            for row in self.other_crosses
            if cross_dimension_key(row["dimension_raw"]) == key
        ]
        return {
            "raw": plain_text(raw).strip(),
            "label": baseline_dimension_label(raw),
            **_base_facts(rows),
        }

    def subject_name(self, subject_id: Any) -> str:
        raw = plain_text(subject_id)
        profile = self.profile_by_subject.get(raw)
        return profile.get("enterprise_name", "") if profile else ""

    def model_assignment_rows(self) -> list[dict[str, Any]]:
        """Stable exploratory/validated cluster assignments, never user/rule groups."""
        rows: list[dict[str, Any]] = []
        seen: set[tuple[int, str]] = set()
        for model_index, model in enumerate(self.models):
            status = model.get("raw_status") or ""
            if model.get("status") not in {"仅探索", "通过验证"}:
                continue
            if model.get("stable") is False:
                continue
            for item in as_list(model.get("assignments")):
                if not isinstance(item, Mapping):
                    continue
                subject_id = plain_text(item.get("subject_id") or item.get("entity_id"))
                cluster_id = plain_text(item.get("cluster_id") or item.get("cluster") or item.get("model_label"))
                if not subject_id or not cluster_id:
                    continue
                key = (model_index, subject_id)
                if key in seen:
                    continue
                seen.add(key)
                profile = self.profile_by_subject.get(subject_id, {})
                rows.append(
                    {
                        "subject_id": subject_id,
                        "enterprise_name": plain_text(profile.get("enterprise_name")),
                        "cluster_id": cluster_id,
                        "cluster_name": plain_text(item.get("cluster_name") or item.get("label") or item.get("name")),
                        "method": plain_text(model.get("method")),
                        "status": model.get("status") or UNKNOWN,
                        "reason": plain_text(model.get("reason")),
                        "model_index": model_index,
                    }
                )
        return rows

    def source_pairs(self) -> list[tuple[str, str]]:
        pairs = []
        for key in ("mcp_server", "tools", "products", "snapshot_id", "run_key", "period", "generated_at", "mode", "complete"):
            value = self.source.get(key)
            if has_value(value):
                if key == "products" and isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
                    rendered = []
                    for product in value:
                        if isinstance(product, Mapping):
                            pid = product.get("product_id") or product.get("id")
                            label = product.get("name") or product_name(pid)
                            rendered.append(plain_text(label) or plain_text(pid))
                        else:
                            rendered.append(product_name(product))
                    value = "、".join(item for item in rendered if item)
                    if not value:
                        continue
                elif key == "complete":
                    value = complete_label(value)
                elif key == "mode":
                    value = mode_label(value)
                elif key == "period":
                    value = period_text(value)
                elif key in {"generated_at", "as_of"}:
                    value = display_datetime(value)
                else:
                    value = scrub_public_copy(value_text(value))
                pairs.append((key_label(key), scrub_public_copy(value)))
        for label, value in flatten_items(self.source.get("quality_report")):
            pairs.append((f"数据质量 · {label}", scrub_public_copy(value)))
        for item in as_list(self.source.get("sources")):
            if isinstance(item, Mapping):
                for label, value in flatten_items(item):
                    pairs.append((f"来源 · {label}", scrub_public_copy(value)))
            elif has_value(item):
                pairs.append(("来源明细", scrub_public_copy(value_text(item))))
        return pairs

    def caliber_pairs(self) -> list[tuple[str, str]]:
        return [(scrub_public_copy(label), scrub_public_copy(value)) for label, value in flatten_items(self.caliber)]

    def subject_pairs(self) -> list[tuple[str, str]]:
        pairs = []
        for key, value in self.subject.items():
            if private_key(key) or not has_value(value) or key in {"business", "mode", "period", "type"}:
                continue
            if isinstance(value, Mapping):
                value = plain_text(value)
            elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
                value = "、".join(value_text(v) for v in value if has_value(v))
            else:
                value = value_text(value)
            if value and value != UNKNOWN:
                pairs.append((key_label(key), value))
        return pairs
