#!/usr/bin/env python3
"""Eight candidate algorithms for the customer cohort profile skill.

Public API
----------
``evaluate(report, rows, settings) -> list[dict]``

The list has one entry per attempted method and uses the exact status values
``未运行``, ``仅探索``, ``通过验证`` and ``不采用``.  The function never trains a
model when the published sample gates are not met, never fills a missing target
with zero, and never turns a later snapshot into a historical feature.

The module is deliberately independent of the MCP client and of the renderer.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import traceback
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from . import modeling_data as data
except ImportError:
    import modeling_data as data

try:
    from . import modeling_algos as algos
except ImportError:
    try:
        import modeling_algos as algos
    except Exception as _algorithm_import_error:  # missing sklearn/scipy/numpy
        algos = None
        _ALGOS_IMPORT_ERROR = str(_algorithm_import_error)
else:
    _ALGOS_IMPORT_ERROR = ""

DEFAULT_SEED = 20250601

STATUS_NOT_RUN = "未运行"
STATUS_EXPLORE = "仅探索"
STATUS_VALIDATED = "通过验证"
STATUS_REJECTED = "不采用"

TASK_LABELS = {
    "cluster": "分群",
    "association": "组合挖掘",
    "classify": "分类",
    "regress": "回归",
    "none": "不建模",
}

METHODS = {
    "kmeans": ("cluster", "K-Means"),
    "gower_kmedoids": ("cluster", "Gower 距离＋K-Medoids"),
    "hdbscan": ("cluster", "HDBSCAN 密度聚类"),
    "fp_growth": ("association", "FP-Growth 频繁组合"),
    "logistic": ("classify", "正则化逻辑回归"),
    "gradient_boosting": ("classify", "梯度提升树分类"),
    "ridge": ("regress", "岭回归"),
    "random_forest": ("regress", "随机森林回归"),
}

_METHOD_ALIASES = {
    "k-means": "kmeans",
    "k_means": "kmeans",
    "mini_batch_kmeans": "kmeans",
    "gower": "gower_kmedoids",
    "kmedoids": "gower_kmedoids",
    "k_medoids": "gower_kmedoids",
    "gower+kmedoids": "gower_kmedoids",
    "fp-growth": "fp_growth",
    "fpgrowth": "fp_growth",
    "logistic_regression": "logistic",
    "regularized_logistic": "logistic",
    "gbdt": "gradient_boosting",
    "gbm": "gradient_boosting",
    "gradient_boost": "gradient_boosting",
    "rf": "random_forest",
}

_TASK_ALIASES = {
    "聚类": "cluster",
    "分群": "cluster",
    "association_rules": "association",
    "关联": "association",
    "组合": "association",
    "分类": "classify",
    "classification": "classify",
    "回归": "regress",
    "regression": "regress",
    "不建模": "none",
    "overview": "none",
}

_IDENTITY_FEATURES = {
    "row_id",
    "subject_id",
    "entity_id",
    "enterprise_name",
    "social_credit_code",
    "credit_code",
    "统一社会信用代码",
    "企业名称",
    "客户名称",
    "group_id",
}


def _normalise_task(value: Any) -> str:
    task = data.text(value).casefold()
    return _TASK_ALIASES.get(task, task)


def _normalise_method(value: Any) -> str:
    method = data.text(value).casefold()
    return _METHOD_ALIASES.get(method, method)


def _method_label(method: str) -> str:
    return METHODS.get(method, (None, method))[1]


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _mean(values: Sequence[float]) -> float:
    return float(sum(values) / len(values)) if values else 0.0


def _fmt(value: Any, digits: int = 3) -> str:
    number = _finite(value)
    return f"{number:.{digits}f}" if number is not None else "—"


def _jsonable(value: Any) -> Any:
    """Remove numpy scalars, sets and non-finite floats before JSON output."""
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_jsonable(item) for item in value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if hasattr(value, "item") and callable(value.item):
        try:
            return _jsonable(value.item())
        except (ValueError, TypeError):
            return None
    return value


def _gate(name: str, required: Any, observed: Any, passed: bool, note: str | None = None) -> dict[str, Any]:
    item = {"name": name, "required": required, "observed": observed, "passed": bool(passed)}
    if note:
        item["note"] = note
    return item


def _entry(task: str, method: str, seed: int | None = None) -> dict[str, Any]:
    return {
        "status": STATUS_NOT_RUN,
        "task": task,
        "task_label": TASK_LABELS.get(task, task),
        "method": method,
        "method_label": _method_label(method),
        "seed": seed,
        "reason": "",
        "target": {"source": "none"},
        "sample": {},
        "gates": [],
        "validation": {},
        "limits": [],
        "warnings": [],
        "features": [],
    }


def _not_run(
    task: str,
    method: str,
    reason: str,
    *,
    seed: int | None = None,
    sample: Mapping[str, Any] | None = None,
    gates: Sequence[Mapping[str, Any]] | None = None,
    target: Mapping[str, Any] | None = None,
    warnings: Sequence[str] | None = None,
    features: Sequence[Mapping[str, Any]] | None = None,
    code: str | None = None,
) -> dict[str, Any]:
    entry = _entry(task, method, seed)
    entry["status"] = STATUS_NOT_RUN
    entry["reason"] = reason
    if code:
        entry["code"] = code
    if sample:
        entry["sample"] = dict(sample)
    if gates:
        entry["gates"] = [dict(gate) for gate in gates]
    if target:
        entry["target"] = dict(target)
    if warnings:
        entry["warnings"] = list(warnings)
    if features:
        entry["features"] = [dict(feature) for feature in features]
    return entry


def _seed(settings: Mapping[str, Any]) -> int:
    try:
        return int(settings.get("seed", DEFAULT_SEED))
    except (TypeError, ValueError):
        return DEFAULT_SEED


def _authorize(settings: Mapping[str, Any]) -> None:
    target = settings.get("target")
    features = settings.get("features") if isinstance(settings.get("features"), Mapping) else {}
    needs_local = bool(
        isinstance(target, Mapping) and data.text(target.get("source")) in ("local_column", "file_column")
    ) or bool(data.as_list(features.get("local_columns"))) or bool(data.as_list(settings.get("files")))
    authorization = settings.get("authorization") if isinstance(settings.get("authorization"), Mapping) else {}
    if needs_local and not authorization.get("local_data"):
        raise data.ModelingDataError(
            "本地列/目标/文件未获本次授权；settings.authorization.local_data 必须为 true。",
            code="local_data_not_authorized",
        )
    if isinstance(target, Mapping) and not target.get("authorized"):
        raise data.ModelingDataError(
            "目标使用未获独立授权；target.authorized 必须为 true。",
            code="target_not_authorized",
        )
    for item in data.as_list(settings.get("files")):
        if isinstance(item, Mapping) and item.get("authorized") is False:
            raise data.ModelingDataError("本地文件标记为未授权，拒绝读取。", code="file_not_authorized")


# ---------------------------------------------------------------------------
# Shared dataset preparation
# ---------------------------------------------------------------------------


def _subject_meta(subject: Mapping[str, Any]) -> dict[str, Any]:
    profile = subject.get("profile") if isinstance(subject.get("profile"), Mapping) else {}
    return {
        "subject_id": subject.get("subject_id"),
        "enterprise_name": subject.get("enterprise_name"),
        "industry": profile.get("industry") or profile.get("industry_name"),
        "size": profile.get("size") or profile.get("scale"),
        "province": profile.get("province"),
        "city": profile.get("city"),
    }


def _feature_rows(dataset: data.Dataset, features: Sequence[data.Feature]) -> list[list[Any]]:
    return [
        [feature.values.get(str(subject["subject_id"])) for feature in features]
        for subject in dataset.subjects
    ]


def _matrix_specs(features: Sequence[data.Feature]) -> list[dict[str, Any]]:
    """Convert loaded Feature values into the plain specs used by algorithms."""
    return [
        {
            "name": feature.name,
            "kind": feature.kind,
            "unit": feature.unit,
        }
        for feature in features
    ]


def _feature_summary(features: Sequence[data.Feature], used: set[str] | None = None, reasons: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    summary = []
    for feature in features:
        item = feature.summary()
        item["used"] = bool(used is None or feature.name in used)
        if reasons and feature.name in reasons:
            item["unused_reason"] = reasons[feature.name]
        summary.append(item)
    return summary


def _missing_ratio(values: Sequence[Any], indexes: Sequence[int] | None = None) -> float:
    selected = list(values) if indexes is None else [values[index] for index in indexes]
    if not selected:
        return 1.0
    missing = sum(1 for value in selected if value is None or value == "" or value == frozenset())
    return missing / len(selected)


def _numeric_values(feature: data.Feature) -> list[float]:
    values = []
    for value in feature.values.values():
        number = algos.finite_number(value)
        if number is not None:
            values.append(number)
    return values


def _profile_groups(dataset: data.Dataset, settings: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """Verified organisation group only; marketing cohorts are never groups.

    ``profile.group_id`` may be a user_group/rule_group label produced by the
    local analysis, so it is deliberately ignored.  A local column is usable
    only when the caller explicitly marks it as a verified organisation field.
    """
    warnings: list[str] = []
    split = settings.get("split") if isinstance(settings.get("split"), Mapping) else {}
    source = data.text(split.get("group_source") or "none").casefold()
    groups = [""] * len(dataset.subjects)
    if source in ("local_column", "verified_org_column"):
        if not split.get("group_verified_org"):
            warnings.append("本地分组列未声明为可核实组织字段，未作为集团切分依据。")
            return groups, warnings
        column = data.text(split.get("group_column"))
        if not column:
            warnings.append("未提供 group_column，未按集团切分。")
            return groups, warnings
        for index, subject in enumerate(dataset.subjects):
            value, _ = data._local_values(subject, column)
            groups[index] = data.text(value)
        return groups, warnings
    return groups, warnings


# ---------------------------------------------------------------------------
# Default unsupervised features
# ---------------------------------------------------------------------------

_IDENTITY_OR_TIME_EXACT = {"id", "name", "code", "time", "date", "month", "year", "period"}
_IDENTITY_OR_TIME_SUFFIX = (
    "_id", "_name", "_code", "_time", "_date", "_month", "_year", "_period",
    "名称", "代码", "日期", "时间", "月份", "年度",
)


def _looks_identity_or_time(field_name: str) -> bool:
    lowered = field_name.casefold()
    return lowered in _IDENTITY_OR_TIME_EXACT or lowered.endswith(_IDENTITY_OR_TIME_SUFFIX)


def _default_unsupervised_features(dataset: data.Dataset, settings: Mapping[str, Any], task: str) -> list[str]:
    """Use safe profile/topic fields when a business user did not hand-pick features."""
    config = settings.get("features") if isinstance(settings.get("features"), Mapping) else {}
    authored = any(data.as_list(config.get(key)) for key in ("local_columns", "profile_fields", "mcp_topics", "mcp_evidence"))
    if dataset.features or authored:
        return []
    selected: list[data.Feature] = []
    profile_fields = ("industry", "size", "province", "city", "keywords", "main_business")
    for field_name in profile_fields:
        kind = "set" if field_name in ("keywords", "main_business") else "categorical"
        feature = data.feature_from_profile({"name": field_name, "field": field_name, "type": kind}, dataset.subjects)
        if feature.summary()["valid_count"]:
            selected.append(feature)
    if task != "association":
        core = data.core_analysis(dataset.report)
        topics = [dict(item) for item in data.as_list(core.get("topics")) if isinstance(item, Mapping)]
        candidates: dict[tuple[str, str], list[float]] = defaultdict(list)
        for record in topics:
            subject_id = data.subject_id_of(record)
            if not subject_id:
                continue
            topic_name = data.text(record.get("topic") or record.get("routing_key"))
            for field_name, raw in record.items():
                key = data.text(field_name)
                if not key or _looks_identity_or_time(key):
                    continue
                number = algos.finite_number(raw) if algos is not None else data.parse_number(raw)
                if number is not None:
                    candidates[(topic_name, key)].append(number)
        chosen = sorted(candidates.items(), key=lambda pair: (-len(pair[1]), pair[0]))[:6]
        for (topic_name, field_name), numbers in chosen:
            if len(numbers) < max(10, len(dataset.subjects) // 5):
                continue
            name = f"{topic_name}_{field_name}" if topic_name else field_name
            feature = data.feature_from_topics(
                {"name": name, "topic": topic_name, "field": field_name, "type": "numeric", "aggregate": "first"},
                dataset.subjects,
                topics,
            )
            if feature.summary()["valid_count"]:
                selected.append(feature)
    if selected:
        seen = {feature.name for feature in selected}
        unique = []
        for feature in selected:
            if feature.name in seen:
                unique.append(feature)
                seen.discard(feature.name)
        dataset.features = unique
        dataset.warnings = [warning for warning in dataset.warnings if warning != "未配置任何特征列。"]
        dataset.sample["feature_count"] = len(unique)
        dataset.sample["feature_columns"] = [feature.name for feature in unique]
        dataset.warnings.append(
            "未手选特征，已从授权报告画像/专题自动采用非标识特征："
            + "、".join(feature.name for feature in unique[:10])
            + "；标识列、时间列和目标字段未被采用。"
        )
        return [feature.name for feature in unique]
    dataset.warnings.append("未手选特征，且报告画像/专题没有可自动采用的非标识特征。")
    return []


# ---------------------------------------------------------------------------
# Clustering
# ---------------------------------------------------------------------------


def _representatives_for(
    subjects: Sequence[Mapping[str, Any]],
    labels: Sequence[int],
    order_by_cluster: Mapping[int, Sequence[int]],
    raw_rows: Sequence[Sequence[Any]],
    *,
    limit: int = 3,
) -> list[dict[str, Any]]:
    clusters = []
    total = len(labels)
    for cluster in sorted({int(label) for label in labels if int(label) >= 0}):
        members = [index for index, label in enumerate(labels) if int(label) == cluster]
        representatives = []
        for index in list(order_by_cluster.get(cluster, []))[:limit]:
            subject = subjects[index]
            representatives.append({**_subject_meta(subject), "distance": None})
        clusters.append(
            {
                "cluster_id": f"cluster_{cluster + 1}",
                "model_label": cluster,
                "size": len(members),
                "share": len(members) / total if total else None,
                "representatives": representatives,
            }
        )
    return clusters


def _cluster_entry(
    dataset: data.Dataset,
    settings: Mapping[str, Any],
    method: str,
    seed: int,
    *,
    labels: Sequence[int],
    subject_ids: Sequence[str],
    sizes: Sequence[int],
    validation: dict[str, Any],
    representatives: Sequence[Mapping[str, Any]],
    signature: Mapping[int, Sequence[Mapping[str, Any]]],
    feature_summary: list[dict[str, Any]],
    sample: dict[str, Any],
    limits: list[str],
    warnings: list[str],
    stable: bool,
    stable_ari: float | None,
) -> dict[str, Any]:
    entry = _entry("cluster", method, seed)
    entry["stable"] = None
    entry["sample"] = sample
    entry["features"] = feature_summary
    entry["validation"] = validation
    entry["warnings"] = warnings
    entry["limits"] = limits
    entry["clusters"] = []
    for item in representatives:
        copied = dict(item)
        copied["signature"] = list(signature.get(int(item["model_label"]), []))
        entry["clusters"].append(copied)
    entry["representatives"] = [
        representative
        for cluster in entry["clusters"]
        for representative in cluster.get("representatives", [])
    ]
    if not labels or len(set(labels)) < 2:
        entry["stable"] = False
        entry["status"] = STATUS_REJECTED
        entry["reason"] = "未能形成至少两个可复现的群，未作为正式客群。"
        entry["gates"] = [_gate("至少两个群", "≥2", len(set(labels)), False)]
        return entry
    if not stable or (stable_ari is not None and stable_ari < 0.5):
        entry["stable"] = False
        entry["status"] = STATUS_REJECTED
        entry["reason"] = (
            f"重采样稳定性不足（ARI {stable_ari:.2f}），分组随样本变化，不能作为正式客群。"
            if stable_ari is not None
            else "重采样稳定性无法评估，不能作为正式客群。"
        )
        entry["gates"] = [
            _gate("重采样平均ARI", "≥0.50 才可供探索发布", stable_ari, False),
            _gate("有效独立主体", "≥100", sample.get("valid_subjects"), sample.get("valid_subjects", 0) >= 100),
        ]
        return entry
    entry["stable"] = True
    entry["stability"] = validation.get("stability")
    entry["status"] = STATUS_EXPLORE
    if stable_ari is not None and stable_ari < 0.6:
        entry["reason"] = (
            f"探索性分群：重采样 ARI {stable_ari:.2f} 一般，可作观察线索，不发布为正式客群。"
        )
        entry["adoptable"] = False
    else:
        entry["reason"] = (
            f"探索性分群：重采样 ARI {stable_ari:.2f}；模型群需业务确认，不能替代用户分组，也不等于客户价值判断。"
        )
        entry["adoptable"] = True
    entry["gates"] = [
        _gate("有效独立主体", "≥100", sample.get("valid_subjects"), sample.get("valid_subjects", 0) >= 100),
        _gate("典型群规模", "每群≥20家", list(sizes), bool(sizes) and min(sizes) >= 20),
        _gate("重采样平均ARI", "≥0.60 供探索发布", stable_ari, stable_ari is not None and stable_ari >= 0.6),
    ]
    if entry.get("adoptable") and sizes and min(sizes) >= 20:
        assignments = []
        unassigned = 0
        for subject_id, label in zip(subject_ids, labels):
            cluster_label = int(label)
            if cluster_label < 0:
                unassigned += 1
                continue
            assignments.append(
                {
                    "subject_id": str(subject_id),
                    "cluster_id": f"cluster_{cluster_label + 1}",
                }
            )
        entry["assignments"] = assignments
        entry["assignment_scope"] = {
            "count": len(assignments),
            "unassigned_count": unassigned,
            "note": "仅模型簇编号，不含用户身份、购买角色、价值或意向标签；未归群/不稳定群不赋值。",
            "cluster_size_min": min(sizes),
            "stability_ari": stable_ari,
        }
    return entry


def _run_cluster(dataset: data.Dataset, settings: Mapping[str, Any], method: str, seed: int) -> dict[str, Any]:
    subject_count = len(dataset.subjects)
    if subject_count < 100:
        sample = {
            "input_rows": dataset.sample.get("input_rows"),
            "unique_subjects": subject_count,
            "valid_subjects": subject_count,
            "feature_count": len(dataset.features),
            "note": "未进入特征可用性筛选；先按独立主体数检查发布门槛。",
        }
        return _not_run(
            "cluster",
            method,
            f"有效独立主体 {subject_count} 家，低于分群发布门槛 100 家；未训练模型。"
            + ("；另：未配置且无法自动采用非标识特征。" if not dataset.features else ""),
            seed=seed,
            sample=sample,
            gates=[_gate("有效独立主体", "≥100", subject_count, False)],
            target={"source": "none"},
            warnings=dataset.warnings,
            features=_feature_summary(dataset.features),
        )
    if not dataset.features:
        return _not_run(
            "cluster",
            method,
            f"独立主体 {subject_count} 家达到数量门槛，但没有配置或可自动采用的非标识特征；未训练。",
            seed=seed,
            sample={"unique_subjects": subject_count, "feature_count": 0},
            target={"source": "none"},
            warnings=dataset.warnings,
        )
    if method in ("kmeans", "hdbscan"):
        bad = [feature.name for feature in dataset.features if feature.kind != "numeric"]
        if bad:
            return _not_run(
                "cluster",
                method,
                f"{_method_label(method)} 只接受数值特征；{', '.join(bad[:3])} 是类别/集合特征，请改用 Gower＋K-Medoids。",
                seed=seed,
                target={"source": "none"},
                features=_feature_summary(dataset.features),
            )
    config = settings.get("cluster") if isinstance(settings.get("cluster"), Mapping) else {}
    max_subject_missing = float(config.get("max_subject_missing_ratio", 0.6 if method == "gower_kmedoids" else 0.5))
    max_feature_missing = float(config.get("max_feature_missing_ratio", 0.8 if method == "gower_kmedoids" else 0.5))
    reasons: dict[str, str] = {}
    used_features: list[data.Feature] = []
    for feature in dataset.features:
        ratio = _missing_ratio(list(feature.values.values()))
        if ratio > max_feature_missing:
            reasons[feature.name] = f"缺失比例 {ratio:.0%} 超过 {max_feature_missing:.0%}"
            continue
        if feature.kind == "numeric":
            numbers = _numeric_values(feature)
            if not numbers or max(numbers) == min(numbers):
                reasons[feature.name] = "有效值不足或训练行为常量"
                continue
        elif feature.kind in ("categorical", "set"):
            observed = [value for value in feature.values.values() if value not in (None, "", frozenset())]
            if len(set(str(value) for value in observed)) < 2:
                reasons[feature.name] = "只有一个取值"
                continue
        used_features.append(feature)
    if len(used_features) < 2:
        return _not_run(
            "cluster",
            method,
            f"可用于分群且非全缺失/非常量的特征不足 2 个（当前 {len(used_features)} 个）。",
            seed=seed,
            target={"source": "none"},
            features=_feature_summary(dataset.features, set(feature.name for feature in used_features), reasons),
        )
    raw_rows = _feature_rows(dataset, used_features)
    valid_indexes: list[int] = []
    excluded = Counter()
    for index, row in enumerate(raw_rows):
        missing = sum(1 for value in row if value is None or value == "" or value == frozenset())
        ratio = missing / len(used_features) if used_features else 1.0
        if missing == len(used_features):
            excluded["all_features_missing"] += 1
        elif ratio > max_subject_missing:
            excluded["too_many_features_missing"] += 1
        else:
            valid_indexes.append(index)
    sample = {
        "input_rows": dataset.sample.get("input_rows"),
        "unique_subjects": len(dataset.subjects),
        "valid_subjects": len(valid_indexes),
        "excluded_subjects": sum(excluded.values()),
        "exclusion_reasons": dict(excluded),
        "feature_count": len(used_features),
    }
    features_summary = _feature_summary(dataset.features, set(feature.name for feature in used_features), reasons)
    if len(valid_indexes) < 100:
        return _not_run(
            "cluster",
            method,
            f"有效独立主体 {len(valid_indexes)} 家，低于分群发布门槛 100 家；未训练模型。",
            seed=seed,
            sample=sample,
            gates=[_gate("有效独立主体", "≥100", len(valid_indexes), False)],
            target={"source": "none"},
            features=features_summary,
        )
    raw = [raw_rows[index] for index in valid_indexes]
    subjects = [dataset.subjects[index] for index in valid_indexes]
    validation: dict[str, Any] = {"seed": seed, "method": method, "preprocessing": "按群内全体有效主体拟合；重采样时重新拟合"}
    limits = [
        "模型群是探索性观察，不覆盖用户确认的分组或 API 事实。",
        "未归群不等于高风险或低价值；群间差异不证明因果。",
        "样本按已确权独立主体计，不把门店、岗位或企业月记录当作客户数。",
    ]
    warnings: list[str] = list(dataset.warnings)
    stable_ari: float | None = None
    labels: list[int] = []
    order_by_cluster: dict[int, list[int]] = {}
    sizes: list[int] = []
    signature: dict[int, list[dict[str, Any]]] = {}

    if method == "kmeans":
        builder = algos.MatrixBuilder(_matrix_specs(used_features), scale=True, include_sets=False).fit(raw)
        matrix = builder.transform(raw)
        if matrix.shape[1] < 2:
            return _not_run("cluster", method, "数值特征标准化后有效列不足 2 个。", seed=seed, sample=sample, features=features_summary)
        max_clusters = min(int(config.get("max_clusters", 8)), len(raw) // 20)
        if max_clusters < 2:
            return _not_run("cluster", method, "有效主体不足以形成两个至少 20 家的群。", seed=seed, sample=sample)
        selection = algos.choose_kmeans(matrix, range(2, max_clusters + 1), seed=seed, min_cluster_size=20)
        chosen = selection.get("chosen")
        validation["k_selection"] = {
            "max_clusters": max_clusters,
            "attempts": selection.get("attempts"),
            "chosen_k": chosen.get("k") if chosen else None,
            "silhouette": chosen.get("silhouette") if chosen else None,
        }
        if not chosen:
            entry = _not_run(
                "cluster",
                method,
                "候选群数均无法形成每群至少 20 家的稳定分群；未发布模型群。",
                seed=seed,
                sample=sample,
                features=features_summary,
            )
            entry["validation"] = validation
            return entry
        labels = chosen["labels"]
        sizes = algos.cluster_sizes(labels)
        order_by_cluster = algos.nearest_center(matrix, labels)
        k = int(chosen["k"])

        def fit_labels(indices: Any) -> Sequence[int]:
            subset = [raw[int(index)] for index in indices]
            fold_builder = algos.MatrixBuilder(_matrix_specs(used_features), scale=True, include_sets=False).fit(subset)
            fold_matrix = fold_builder.transform(subset)
            return algos.KMeans(n_clusters=k, n_init=10, random_state=seed).fit(fold_matrix).labels_

        stability = algos.bootstrap_stability(len(raw), fit_labels, seed=seed + 1, rounds=int(config.get("stability_bootstraps", 20)))
    elif method == "gower_kmedoids":
        max_subjects = int(config.get("max_distance_subjects", 2000))
        if len(raw) > max_subjects:
            return _not_run(
                "cluster",
                method,
                f"Gower 距离矩阵需要 {len(raw)}×{len(raw)}，超过配置上限 {max_subjects}；请缩小样本或改用 K-Means/HDBSCAN。",
                seed=seed,
                sample=sample,
                features=features_summary,
            )
        distance, distance_meta = algos.gower_matrix(_matrix_specs(used_features), raw, weights=config.get("weights"))
        validation["distance"] = {
            "kind": "gower",
            "weights": config.get("weights") or {feature.name: 1.0 for feature in used_features},
            "no_shared_pairs": distance_meta.get("no_shared_pairs", 0),
            "numeric_ranges": distance_meta.get("ranges"),
        }
        max_clusters = min(int(config.get("max_clusters", 8)), len(raw) // 20)
        selection = algos.choose_kmedoids(distance, range(2, max_clusters + 1), seed=seed, min_cluster_size=20)
        chosen = selection.get("chosen")
        validation["k_selection"] = {
            "max_clusters": max_clusters,
            "attempts": selection.get("attempts"),
            "chosen_k": chosen.get("k") if chosen else None,
            "silhouette": chosen.get("silhouette") if chosen else None,
            "cost": chosen.get("cost") if chosen else None,
        }
        if not chosen:
            entry = _not_run("cluster", method, "候选群数均无法形成每群至少 20 家的 Gower 分群；未发布模型群。", seed=seed, sample=sample, features=features_summary)
            entry["validation"] = validation
            return entry
        labels = chosen["labels"]
        sizes = algos.cluster_sizes(labels)
        order_by_cluster = algos.medoid_representatives(distance, labels, chosen["medoids"])
        k = int(chosen["k"])

        def fit_labels(indices: Any) -> Sequence[int]:
            subset = [raw[int(index)] for index in indices]
            fold_distance, _ = algos.gower_matrix(_matrix_specs(used_features), subset, weights=config.get("weights"))
            fold = algos.k_medoids(fold_distance, k, seed=seed, n_init=2, max_iter=30)
            return fold["labels"]

        stability = algos.bootstrap_stability(
            len(raw), fit_labels, seed=seed + 1, rounds=int(config.get("stability_bootstraps", 10)), sample_ratio=0.7
        )
    elif method == "hdbscan":
        builder = algos.MatrixBuilder(_matrix_specs(used_features), scale=True, include_sets=False).fit(raw)
        matrix = builder.transform(raw)
        min_cluster_size = max(20, int(config.get("min_cluster_size", 20)))
        min_samples = max(1, int(config.get("min_samples", 10)))
        fitted = algos.fit_hdbscan(matrix, min_cluster_size=min_cluster_size, min_samples=min_samples)
        labels = fitted["labels"]
        sizes = algos.cluster_sizes(labels, ignore=-1)
        noise = fitted["noise"]
        order_by_cluster = algos.nearest_center(matrix, labels)
        validation["density"] = {
            "min_cluster_size": min_cluster_size,
            "min_samples": min_samples,
            "noise_count": noise,
            "noise_ratio": noise / len(labels) if labels else None,
            "cluster_count": fitted["clusters"],
        }
        if fitted["clusters"] < 2:
            entry = _not_run("cluster", method, "HDBSCAN 未形成至少两个密度群；未作为正式客群。", seed=seed, sample=sample, features=features_summary)
            entry["validation"] = validation
            entry["status"] = STATUS_REJECTED
            return entry
        if sizes and min(sizes) < 20:
            limits.append("存在不足 20 家的密度群；按设计门槛未将其发布为典型客群。")

        def fit_labels(indices: Any) -> Sequence[int]:
            subset = [raw[int(index)] for index in indices]
            fold_builder = algos.MatrixBuilder(_matrix_specs(used_features), scale=True, include_sets=False).fit(subset)
            fold_matrix = fold_builder.transform(subset)
            return algos.fit_hdbscan(fold_matrix, min_cluster_size=min_cluster_size, min_samples=min_samples)["labels"]

        stability = algos.bootstrap_stability(len(raw), fit_labels, seed=seed + 1, rounds=int(config.get("stability_bootstraps", 10)))
    else:
        return _not_run("cluster", method, f"未知分群方法：{method}。", seed=seed)

    if not labels:
        return _not_run("cluster", method, "分群没有返回有效标签。", seed=seed, sample=sample, features=features_summary)
    stable_ari = stability.get("mean_ari") if isinstance(stability, dict) else None
    validation["stability"] = stability
    validation["cluster_sizes"] = sizes
    # Agreement with existing profile groupings is descriptive only.
    industry = [data.text((subject.get("profile") or {}).get("industry") or (subject.get("profile") or {}).get("industry_name")) for subject in subjects]
    if len(set(industry)) >= 2 and len(set(labels)) >= 2:
        try:
            validation["agreement_with_existing_industry"] = float(algos.adjusted_rand_score(labels, industry))
            validation["agreement_note"] = "仅为与既有行业标签的描述性一致性，不是模型好坏或业务价值判据。"
        except ValueError:
            pass
    signature = {
        int(cluster): algos.feature_signature(_matrix_specs(used_features), raw, labels, int(cluster))
        for cluster in set(labels)
        if int(cluster) >= 0
    }
    representatives = _representatives_for(subjects, labels, order_by_cluster, raw)
    used_names = {feature.name for feature in used_features}
    entry = _cluster_entry(
        dataset,
        settings,
        method,
        seed,
        labels=labels,
        subject_ids=[str(subject["subject_id"]) for subject in subjects],
        sizes=sizes,
        validation=validation,
        representatives=representatives,
        signature=signature,
        feature_summary=_feature_summary(dataset.features, used_names, reasons),
        sample=sample,
        limits=limits,
        warnings=warnings,
        stable=stable_ari is not None and stable_ari >= 0.5,
        stable_ari=stable_ari,
    )
    return _jsonable(entry)


# ---------------------------------------------------------------------------
# FP-Growth association
# ---------------------------------------------------------------------------


def _association_transactions(
    dataset: data.Dataset,
    features: Sequence[data.Feature],
    settings: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    transactions: list[dict[str, Any]] = []
    excluded = Counter()
    warnings: list[str] = []
    numeric_ignored = [feature.name for feature in features if feature.kind == "numeric"]
    if numeric_ignored:
        warnings.append(f"关联挖掘只使用类别/多值特征；已忽略数值特征：{', '.join(numeric_ignored[:5])}。")
    groups, group_warnings = _profile_groups(dataset, settings)
    warnings.extend(group_warnings)
    if not any(groups):
        warnings.append("没有显式可核实的组织字段，未做单一集团驱动排除；profile.group_id 不当作集团 ID。")
    for subject_index, subject in enumerate(dataset.subjects):
        items: set[str] = set()
        for feature in features:
            if feature.kind not in ("categorical", "set"):
                continue
            value = feature.values.get(str(subject["subject_id"]))
            if value is None or value == "" or value == frozenset():
                continue
            if feature.kind == "set":
                for part in value:
                    if data.text(part):
                        items.add(f"{feature.name}={data.text(part)}")
            else:
                items.add(f"{feature.name}={data.text(value)}")
        if not items:
            excluded["no_items"] += 1
            continue
        transactions.append(
            {
                "subject_id": str(subject["subject_id"]),
                "meta": _subject_meta(subject),
                "items": sorted(items),
                "group": groups[subject_index] if subject_index < len(groups) else "",
            }
        )
    return transactions, [{"name": feature.name, "kind": feature.kind} for feature in features], warnings


def _run_association(dataset: data.Dataset, settings: Mapping[str, Any], method: str, seed: int) -> dict[str, Any]:
    subject_count = len(dataset.subjects)
    if not dataset.features:
        sample = {"input_rows": dataset.sample.get("input_rows"), "unique_subjects": subject_count, "subjects_with_items": 0}
        if subject_count < 100:
            return _not_run(
                "association",
                method,
                f"有效独立主体 {subject_count} 家，低于组合挖掘发布门槛 100 家；未训练/挖掘；另无可用类别特征。",
                seed=seed,
                sample=sample,
                gates=[_gate("相关字段可判断的独立主体", "≥100", subject_count, False)],
                target={"source": "none"},
                warnings=dataset.warnings,
            )
        return _not_run(
            "association",
            method,
            f"独立主体 {subject_count} 家达到数量门槛，但没有配置或可自动采用的类别/多值特征；未挖掘。",
            seed=seed,
            sample=sample,
            target={"source": "none"},
            warnings=dataset.warnings,
        )
    config = settings.get("association") if isinstance(settings.get("association"), Mapping) else {}
    transactions, feature_info, warnings = _association_transactions(dataset, dataset.features, settings)
    sample = {
        "input_rows": dataset.sample.get("input_rows"),
        "unique_subjects": len(dataset.subjects),
        "subjects_with_items": len(transactions),
        "excluded_no_items": len(dataset.subjects) - len(transactions),
        "item_count": len({item for transaction in transactions for item in transaction["items"]}),
    }
    gates = [_gate("相关字段可判断的独立主体", "≥100", len(transactions), len(transactions) >= 100)]
    if len(transactions) < 100:
        return _not_run(
            "association",
            method,
            f"可用于组合挖掘的独立主体 {len(transactions)} 家（名单独立主体 {len(dataset.subjects)} 家），低于发布门槛 100 家；未训练/挖掘。",
            seed=seed,
            sample=sample,
            gates=gates,
            target={"source": "none"},
            warnings=warnings,
            features=feature_info,
        )
    # The published design gate is at least 10 enterprises and 5% of the
    # judgeable subjects; configuration may tighten but never weaken it.
    min_ratio = max(0.05, float(config.get("min_support_ratio", 0.05)))
    min_count_config = max(10, int(config.get("min_support_count", 10)))
    min_count = max(min_count_config, int(math.ceil(min_ratio * len(transactions))))
    min_confidence = max(0.0, min(1.0, float(config.get("min_confidence", 0.5))))
    min_lift = max(1.0, float(config.get("min_lift", 1.2)))
    max_items = max(2, int(config.get("max_items", 3)))
    max_itemsets = max(1, int(config.get("max_itemsets", 5000)))
    sets = [set(transaction["items"]) for transaction in transactions]
    itemsets, truncated = algos.mine_frequent_itemsets(
        sets, min_count, max_items=max_items, max_itemsets=max_itemsets
    )
    rules = algos.derive_rules(
        itemsets,
        sets,
        min_confidence=min_confidence,
        min_lift=min_lift,
        min_support_count=min_count,
        max_rules=max(1, int(config.get("max_rules", 80))),
    )
    exclude_pairs = []
    for pair in data.as_list(config.get("exclude_pairs")):
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            exclude_pairs.append({data.text(pair[0]), data.text(pair[1])})
    groups = [transaction["group"] for transaction in transactions]
    group_counts = Counter(group for group in groups if group)
    # Deterministic holdout half for direction recheck.
    order = list(range(len(transactions)))
    import random as _random

    _random.Random(seed).shuffle(order)
    half = max(1, len(order) // 2)
    verification = [transactions[index] for index in order[:half]]
    holdout = [transactions[index] for index in order[half:]]
    verification_sets = [set(transaction["items"]) for transaction in verification]
    holdout_sets = [set(transaction["items"]) for transaction in holdout]
    published: list[dict[str, Any]] = []
    excluded_rules: list[dict[str, Any]] = []
    for rule in rules:
        union = set(rule["antecedent"]) | set(rule["consequent"])
        if any(pair <= union for pair in exclude_pairs):
            excluded_rules.append({"antecedent": rule["antecedent"], "consequent": rule["consequent"], "reason": "同义/层级必然共现，已排除"})
            continue
        if group_counts:
            supporting_groups = Counter(
                transaction["group"] for transaction in transactions
                if set(rule["antecedent"]) <= set(transaction["items"]) and set(rule["consequent"]) <= set(transaction["items"]) and transaction["group"]
            )
            total_support = sum(supporting_groups.values())
            share = max(supporting_groups.values()) / total_support if total_support else 0.0
            if share >= float(config.get("max_group_share", 0.8)):
                excluded_rules.append(
                    {
                        "antecedent": rule["antecedent"],
                        "consequent": rule["consequent"],
                        "reason": f"单一集团支撑占比 {share:.0%}，按设计排除",
                    }
                )
                continue
        else:
            share = None
        if rule["support_count"] < min_count or rule["support_ratio"] < min_ratio:
            excluded_rules.append({"antecedent": rule["antecedent"], "consequent": rule["consequent"], "reason": "支持度不足"})
            continue
        hold = algos.evaluate_rule(rule, holdout_sets)
        reproduced = bool(
            hold["support_count"] >= max(2, int(math.ceil(min_ratio * len(holdout_sets) * 0.5)))
            and hold["lift"] >= 1.0
            and hold["confidence"] >= 0.3
        )
        item = {
            **rule,
            "max_group_share": share,
            "holdout": hold,
            "reproduced": reproduced,
            "direction_reproduced": bool(hold["lift"] >= 1.0),
        }
        if not reproduced:
            item["reason"] = "保留子样本未复现支持度或方向，降为线索"
            excluded_rules.append(item)
            continue
        representatives = []
        antecedent = set(rule["antecedent"])
        consequent = set(rule["consequent"])
        for transaction in transactions:
            if antecedent <= set(transaction["items"]) and consequent <= set(transaction["items"]):
                representatives.append(transaction["meta"])
                if len(representatives) >= 2:
                    break
        item["examples"] = representatives
        published.append(item)
    published.sort(key=lambda item: (-item["lift"], -item["confidence"], -item["support_count"]))
    validation = {
        "seed": seed,
        "min_support_count": min_count,
        "min_support_ratio": min_ratio,
        "min_confidence": min_confidence,
        "min_lift": min_lift,
        "max_items": max_items,
        "itemsets": itemsets[:20],
        "itemsets_truncated": truncated,
        "rule_count_before_filters": len(rules),
        "published_rule_count": len(published),
        "reproducibility": "按固定种子把主体分成两半；全部规则在保留半样本上复核支持度、提升度方向",
        "verification_transactions": len(verification_sets),
        "holdout_transactions": len(holdout_sets),
        "group_rule_exclusions": sum(1 for item in excluded_rules if "集团" in item.get("reason", "")),
    }
    entry = _entry("association", method, seed)
    entry.update(
        {
            "sample": sample,
            "features": feature_info,
            "validation": validation,
            "warnings": warnings,
            "limits": [
                "频繁组合只描述共同出现，不等于采购意向、成交率或因果。",
                "支持度按已确权独立主体计；组合至少 10 家且不低于 5% 才发布。",
                "单一集团驱动、同义/层级必然共现的组合不作为业务发现。",
                "未复现的方向只作为探索线索，不进入正式规则。",
            ],
            "rules": published[:20],
            "excluded_rules": excluded_rules[:20],
            "representatives": [example for rule in published[:5] for example in rule.get("examples", [])][:10],
        }
    )
    if not published:
        entry["status"] = STATUS_REJECTED
        entry["reason"] = "未发现同时达到支持度、置信度、提升度且可在保留子样本复现的组合。"
        entry["gates"] = gates + [_gate("可复现组合", "≥1条", 0, False)]
    else:
        entry["status"] = STATUS_EXPLORE
        entry["adoptable"] = True
        entry["reason"] = (
            f"探索性组合：{len(published)} 条规则达到支持度/提升度并可在保留半样本复现；仅作共同业务特征的线索，不代表采购意向。"
        )
        entry["gates"] = gates + [
            _gate("组合支持度", f"≥{min_count}家且≥{min_ratio:.0%}", [rule["support_count"] for rule in published], True)
        ]
    return _jsonable(entry)


# ---------------------------------------------------------------------------
# Supervised split gates
# ---------------------------------------------------------------------------


def _class_gate(labels: Sequence[str], train: Sequence[int], test: Sequence[int]) -> tuple[list[dict[str, Any]], bool]:
    train_counts = Counter(labels[index] for index in train)
    test_counts = Counter(labels[index] for index in test)
    classes = sorted(set(labels))
    gates = [
        _gate(
            "训练集每个目标类别",
            "每类≥30家",
            {label: train_counts.get(label, 0) for label in classes},
            all(train_counts.get(label, 0) >= 30 for label in classes),
        ),
        _gate(
            "最终留出每个目标类别",
            "每类≥10家",
            {label: test_counts.get(label, 0) for label in classes},
            all(test_counts.get(label, 0) >= 10 for label in classes),
        ),
    ]
    return gates, all(item["passed"] for item in gates)


def _regression_gate(used: int, test: Sequence[int]) -> tuple[list[dict[str, Any]], bool]:
    gates = [
        _gate("进入切分的独立主体", "≥200", used, used >= 200),
        _gate("最终留出独立主体", "≥40", len(test), len(test) >= 40),
    ]
    return gates, all(item["passed"] for item in gates)


def _split_record(task: str, mode: str, train: Sequence[int], test: Sequence[int], periods: Sequence[str], groups: Sequence[str]) -> dict[str, Any]:
    train_periods = sorted({periods[index] for index in train if periods[index]})
    test_periods = sorted({periods[index] for index in test if periods[index]})
    train_groups = {groups[index] for index in train if groups[index]}
    test_groups = {groups[index] for index in test if groups[index]}
    return {
        "mode": mode,
        "seed": None,
        "train_count": len(train),
        "test_count": len(test),
        "train_periods": train_periods,
        "test_periods": test_periods,
        "time_forward": bool(train_periods and test_periods and max(train_periods) < min(test_periods)),
        "group_disjoint": not bool(train_groups & test_groups),
        "train_groups": len(train_groups),
        "test_groups": len(test_groups),
        "train_index": list(train),
        "test_index": list(test),
    }


def _random_split(task: str, labels: Sequence[str] | None, target: Sequence[float] | None, n: int, settings: Mapping[str, Any], seed: int) -> tuple[list[int], list[int]]:
    split_config = settings.get("split") if isinstance(settings.get("split"), Mapping) else {}
    fraction = float(split_config.get("test_fraction", 0.25))
    fraction = min(0.5, max(0.1, fraction))
    if task == "classify" and labels is not None:
        counts = Counter(labels)
        test_index: list[int] = []
        import random as _random

        rng = _random.Random(seed)
        for label in sorted(counts):
            positions = [index for index, value in enumerate(labels) if value == label]
            rng.shuffle(positions)
            test_count = max(10, int(round(fraction * len(positions))))
            test_count = min(test_count, max(0, len(positions) - 30))
            if test_count <= 0:
                test_count = min(len(positions), max(0, len(positions) // 3))
            test_index.extend(positions[:test_count])
        train_index = [index for index in range(n) if index not in set(test_index)]
        return train_index, test_index
    import random as _random

    order = list(range(n))
    _random.Random(seed).shuffle(order)
    test_size = max(40, int(round(fraction * n)))
    test_size = min(test_size, max(0, n - 30))
    return order[test_size:], order[:test_size]


def _time_split(
    task: str,
    labels: Sequence[str] | None,
    n: int,
    periods: Sequence[str],
    settings: Mapping[str, Any],
    seed: int,
) -> tuple[list[int], list[int], list[int]]:
    split_config = settings.get("split") if isinstance(settings.get("split"), Mapping) else {}
    fraction = float(split_config.get("test_fraction", 0.25))
    unique = sorted({period for period in periods if period})
    placed = [index for index in range(n) if periods[index]]
    if len(unique) < 2:
        return [], [], placed
    test_index: list[int] = []
    used_periods: list[str] = []
    target_test = max(10, int(round(fraction * n)), 40 if task == "regress" else 0)
    for period in reversed(unique):
        used_periods.append(period)
        test_index = [index for index in placed if periods[index] in used_periods]
        train_index = [index for index in placed if periods[index] not in used_periods]
        if len(train_index) < 10 or len(test_index) < 2:
            continue
        if len(test_index) < target_test:
            continue
        if task == "classify" and labels is not None:
            train_counts = Counter(labels[index] for index in train_index)
            test_counts = Counter(labels[index] for index in test_index)
            classes = sorted(set(labels))
            if any(train_counts.get(label, 0) < 30 for label in classes):
                continue
            if any(test_counts.get(label, 0) < 10 for label in classes):
                continue
        return train_index, test_index, placed
    # Return the largest latest-period attempt so the caller can report the
    # exact reason without training.
    test_index = [index for index in placed if periods[index] in used_periods]
    train_index = [index for index in placed if periods[index] not in used_periods]
    return train_index, test_index, placed


def _group_split(
    task: str,
    labels: Sequence[str] | None,
    n: int,
    groups: Sequence[str],
    settings: Mapping[str, Any],
    seed: int,
) -> tuple[list[int], list[int], list[int]]:
    split_config = settings.get("split") if isinstance(settings.get("split"), Mapping) else {}
    fraction = float(split_config.get("test_fraction", 0.25))
    target_test = max(10, int(round(fraction * n)), 40 if task == "regress" else 0)
    group_index: dict[str, list[int]] = defaultdict(list)
    missing_groups = []
    for index, group in enumerate(groups):
        if group:
            group_index[group].append(index)
        else:
            missing_groups.append(index)
    if len(group_index) < 2:
        return [], [], []
    names = sorted(group_index)
    import random as _random

    best: tuple[list[int], list[int]] | None = None
    for attempt in range(200):
        rng = _random.Random(seed + attempt)
        rng.shuffle(names)
        test_groups: list[str] = []
        test_index: list[int] = []
        for name in names:
            test_groups.append(name)
            test_index = [index for group in test_groups for index in group_index[group]]
            if len(test_index) >= target_test:
                break
        train_index = [index for name in names if name not in set(test_groups) for index in group_index[name]]
        if not train_index or not test_index:
            continue
        if task == "classify" and labels is not None:
            gates, passed = _class_gate(labels, train_index, test_index)
            if not passed:
                continue
        if task == "regress" and len(test_index) < 40:
            continue
        if best is None:
            best = (train_index, test_index)
        if abs(len(test_index) - target_test) <= max(1, int(0.05 * n)):
            included = sorted(set(train_index) | set(test_index))
            return train_index, test_index, included
    if best is not None:
        included = sorted(set(best[0]) | set(best[1]))
        return best[0], best[1], included
    return [], [], []


def _choose_split(
    task: str,
    labels: Sequence[str] | None,
    target_values: Sequence[float] | None,
    periods: Sequence[str],
    groups: Sequence[str],
    settings: Mapping[str, Any],
    seed: int,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    split_config = settings.get("split") if isinstance(settings.get("split"), Mapping) else {}
    requested = data.text(split_config.get("mode") or "auto").casefold()
    attempts: list[dict[str, Any]] = []
    n = len(periods)

    def evaluate_attempt(mode: str, train: list[int], test: list[int]) -> tuple[dict[str, Any] | None, list[dict[str, Any]], bool]:
        if not train or not test:
            return None, [], False
        if task == "classify" and labels is not None:
            gates, passed = _class_gate(labels, train, test)
        else:
            gates, passed = _regression_gate(len(train) + len(test), test)
        record = _split_record(task, mode, train, test, periods, groups)
        record["seed"] = seed
        attempts.append({"mode": mode, "passed": passed, "train_count": len(train), "test_count": len(test), "gates": gates})
        return record, gates, passed

    modes = [requested]
    if requested == "auto":
        modes = []
        if len({period for period in periods if period}) >= 2:
            modes.append("time")
        if len({group for group in groups if group}) >= 2:
            modes.append("group")
        modes.append("random")
    for mode in modes:
        if mode == "time":
            train, test, placed = _time_split(task, labels, n, periods, settings, seed)
            if placed and len(placed) < n:
                attempts.append(
                    {
                        "mode": "time",
                        "passed": False,
                        "note": f"{n - len(placed)} 个主体缺少结果期，无法进入向前时间切分。",
                    }
                )
            record, gates, passed = evaluate_attempt("time", train, test)
            if record is not None:
                record["time_forward"] = True
                record["unplaced_count"] = n - len(placed)
        elif mode == "group":
            train, test, placed = _group_split(task, labels, n, groups, settings, seed)
            record, gates, passed = evaluate_attempt("group", train, test)
            if record is not None:
                record["group_disjoint"] = True
                record["unplaced_count"] = n - len(placed)
        elif mode == "random":
            train, test = _random_split(task, labels, target_values, n, settings, seed)
            record, gates, passed = evaluate_attempt("random", train, test)
        else:
            continue
        if record is not None and passed:
            record["gate_attempts"] = attempts
            return record, gates, attempts
    # No split met the gate.  Return the last attempt's details for a frank
    # "未运行" result; never train on it.
    return {}, attempts[-1].get("gates", []) if attempts else [], attempts


# ---------------------------------------------------------------------------
# Supervised model preparation and validation
# ---------------------------------------------------------------------------


def _target_period_start(period: str) -> datetime | None:
    parsed = data.parse_period(period)
    if parsed is None:
        return None
    try:
        return datetime.fromisoformat(parsed[1]).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _check_feature_point_in_time(
    dataset: data.Dataset,
    target: data.Target,
    feature_config: Mapping[str, Any],
    settings: Mapping[str, Any],
) -> None:
    """Every historical feature needs an explicit, early-enough availability time."""
    target_start: datetime | None = None
    if target.source == "mcp_estore_sales":
        target_month = data.text(target.meta.get("target_month"))
        if target_month:
            start, _ = data.month_bounds(target_month)
            target_start = datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc)
    local_sources = [
        feature for feature in dataset.features
        if feature.source in ("row.local", "local", "report.profile") or feature.source.startswith(("file:", "report.topics:"))
    ]
    evidence_sources = [
        feature for feature in dataset.features if feature.source.startswith("report.evidence:")
    ]
    for feature in evidence_sources:
        if not feature.as_of:
            raise data.ModelingDataError(
                f"证据特征 {feature.name} 未提供 as_of；历史目标回测不能使用取得时点不明的快照。",
                code="feature_as_of_missing",
            )
        if target_start is not None:
            as_of = data.parse_timestamp(feature.as_of)
            if as_of is None or as_of > target_start:
                raise data.ModelingDataError(
                    f"证据特征 {feature.name} 的可得时点不早于目标月开始；晚快照不能预测历史目标。",
                    code="feature_as_of_invalid",
                )
    if target.source == "mcp_estore_sales" and local_sources:
        as_of_raw = data.text(feature_config.get("as_of"))
        if not as_of_raw:
            raise data.ModelingDataError(
                "MCP 目标同时使用本地特征时必须提供 features.as_of，且不得晚于目标月开始。",
                code="feature_as_of_missing",
            )
        as_of = data.parse_timestamp(as_of_raw)
        if as_of is None or (target_start is not None and as_of > target_start):
            raise data.ModelingDataError(
                "本地特征的 features.as_of 不早于 MCP 目标月开始；晚快照不能预测历史目标。",
                code="feature_as_of_invalid",
            )


def _mask_future_feature_values(
    features: Sequence[data.Feature],
    subjects: Sequence[Mapping[str, Any]],
    target: data.Target,
) -> tuple[list[data.Feature], list[str]]:
    warnings: list[str] = []
    for feature in features:
        as_of = data.parse_timestamp(feature.as_of) if feature.as_of else None
        if as_of is None:
            continue
        masked = 0
        for subject in subjects:
            subject_id = str(subject["subject_id"])
            if target.values.get(subject_id) is None:
                continue
            period = target.periods.get(subject_id)
            period_start = _target_period_start(period) if period else None
            same_period_is_late = target.source != "mcp_estore_sales"
            if period_start is not None and (
                as_of > period_start or (same_period_is_late and as_of == period_start)
            ) and feature.values.get(subject_id) is not None:
                feature.values[subject_id] = None
                masked += 1
        if masked:
            feature.meta["masked_future_values"] = masked
            warnings.append(f"特征 {feature.name} 有 {masked} 个值在目标期开始后才可得，已按缺失处理。")
    return features, warnings


def _prepare_supervised(
    dataset: data.Dataset,
    settings: Mapping[str, Any],
    task: str,
    seed: int,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return ``(context, not_run_entry)``; no model is fitted here."""
    target = dataset.target
    if target is None:
        return None, _not_run(task, "auto", "没有提供可核实的历史目标；未训练监督模型。", seed=seed)
    if task == "classify" and target.kind not in ("categorical", "binary_increase"):
        return None, _not_run(task, "auto", "分类任务需要真实类别目标；当前目标是连续值，未训练。", seed=seed, target=target.summary())
    if task == "regress" and target.kind != "numeric":
        return None, _not_run(task, "auto", "回归任务需要同期间同单位的连续真实值；当前目标不是数值。", seed=seed, target=target.summary())
    target_config = settings.get("target") if isinstance(settings.get("target"), Mapping) else {}
    leakage_names = data.leaked_feature_names(target_config) | _IDENTITY_FEATURES
    forbidden = {data.text(value) for value in data.as_list((settings.get("features") or {}).get("forbidden")) if data.text(value)}
    leakage_names |= forbidden
    target_month = data.text(target.meta.get("target_month")) if target.source == "mcp_estore_sales" else ""
    if target_month:
        leakage_names |= {
            data.text(target.meta.get("sales_field")),
            data.text(target.meta.get("yoy_field")),
        } - {""}
    if target_month:
        for feature in dataset.features:
            if data.text(feature.meta.get("source_field")) not in leakage_names:
                continue
            wanted = feature.meta.get("business_time")
            wanted_value = (
                data.text(wanted.get("month")) if isinstance(wanted, Mapping)
                else data.text(wanted)
            )
            if wanted_value == target_month:
                raise data.ModelingDataError(
                    f"特征 {feature.name} 直接使用了目标月 {target_month} 的目标字段；为防止目标泄漏未训练。",
                    code="target_leakage_config",
                )
    features: list[data.Feature] = []
    reasons: dict[str, str] = {}
    for feature in dataset.features:
        sources = {
            feature.name,
            data.text(feature.meta.get("column")),
            data.text(feature.meta.get("field")),
            data.text(feature.meta.get("source_field")),
        }
        overlap = {value for value in sources if value and value in leakage_names}
        if overlap:
            raise data.ModelingDataError(
                f"特征 {feature.name} 使用了目标/身份列 {', '.join(sorted(overlap))}；为防止目标泄漏未训练。",
                code="target_leakage_config",
            )
        values = [value for value in feature.values.values() if value not in (None, "", frozenset())]
        if not values:
            reasons[feature.name] = "全部缺失"
            continue
        if _missing_ratio(list(feature.values.values())) > 0.85:
            reasons[feature.name] = "缺失比例超过85%"
            continue
        features.append(feature)
    if not features:
        return None, _not_run(task, "auto", "没有可用于监督学习的有效特征。", seed=seed, target=target.summary())
    feature_config = settings.get("features") if isinstance(settings.get("features"), Mapping) else {}
    _check_feature_point_in_time(dataset, target, feature_config, settings)
    features, warnings = _mask_future_feature_values(features, dataset.subjects, target)
    labels: list[str] | None = [] if task == "classify" else None
    target_values: list[float] | None = [] if task == "regress" else None
    included: list[int] = []
    excluded = Counter()
    n = len(dataset.subjects)
    subject_missing: list[float] = []
    for index, subject in enumerate(dataset.subjects):
        subject_id = str(subject["subject_id"])
        raw = target.values.get(subject_id)
        if raw is None:
            excluded["target_unknown"] += 1
            continue
        if task == "classify":
            labels.append(data.text(raw))
        else:
            number = algos.finite_number(raw)
            if number is None:
                excluded["target_not_numeric"] += 1
                if labels is not None:
                    labels.pop()
                continue
            target_values.append(number)
        subject_missing.append(_feature_row_missing(features, subject))
        included.append(index)
    if task == "classify":
        assert labels is not None
        # Keep labels and included indices aligned after any non-numeric target
        # removal (classification never removes values at this stage).
        labels = labels[: len(included)]
    max_subject_missing = float((settings.get("validation") or {}).get("max_subject_missing_ratio", 0.5))
    final_subjects: list[int] = []
    for position, index in enumerate(included):
        if subject_missing[position] > max_subject_missing:
            excluded["too_many_features_missing"] += 1
            continue
        final_subjects.append(index)
    # Rebuild labels/targets aligned to final subjects.
    if task == "classify":
        labels = [data.text(target.values[str(dataset.subjects[index]["subject_id"])]) for index in final_subjects]
        assert labels is not None
    else:
        target_values = [float(target.values[str(dataset.subjects[index]["subject_id"])]) for index in final_subjects]
        assert target_values is not None
    n = len(final_subjects)
    sample = {
        "input_rows": dataset.sample.get("input_rows"),
        "unique_subjects": len(dataset.subjects),
        "target_known": sum(1 for value in target.values.values() if value is not None),
        "target_missing": sum(1 for value in target.values.values() if value is None),
        "feature_usable_subjects": n,
        "excluded": dict(excluded),
        "feature_count": len(features),
        "target_missing_reasons": target.missing,
        "feature_availability_excluded": dataset.sample.get("feature_availability_excluded", {}),
        "unconfirmed_rows": dataset.sample.get("unconfirmed_rows", 0),
    }
    if task == "classify":
        assert labels is not None
        counts = Counter(labels)
        if len(counts) < 2:
            return None, _not_run(
                task,
                "auto",
                f"分类目标只有一个类别（{next(iter(counts)) if counts else '无'}），无法训练和验证。",
                seed=seed,
                sample=sample,
                target=target.summary(),
                features=_feature_summary(dataset.features, {feature.name for feature in features}, reasons),
            )
        if min(counts.values()) < 40:
            return None, _not_run(
                task,
                "auto",
                "分类目标存在每类不足 40 家的类别；设计门槛要求训练每类≥30、留出每类≥10，未训练。",
                seed=seed,
                sample={**sample, "class_counts": dict(counts)},
                gates=[
                    _gate("每个目标类别", "≥40家（才能切出训练30+留出10）", dict(counts), False)
                ],
                target=target.summary(),
                features=_feature_summary(dataset.features, {feature.name for feature in features}, reasons),
            )
    else:
        assert target_values is not None
        if n < 200:
            return None, _not_run(
                task,
                "auto",
                f"有真实数值目标的独立主体 {n} 家，低于回归发布门槛 200 家；未训练。",
                seed=seed,
                sample=sample,
                gates=[_gate("有真实目标值的独立主体", "≥200", n, False)],
                target=target.summary(),
                features=_feature_summary(dataset.features, {feature.name for feature in features}, reasons),
            )
    periods = [data.text(target.periods.get(str(dataset.subjects[index]["subject_id"]))) for index in final_subjects]
    groups, group_warnings = _profile_groups(dataset, settings)
    warnings.extend(group_warnings)
    groups = [groups[index] for index in final_subjects]
    if task == "classify":
        groups_for_split = groups
        labels_for_split = labels
        target_for_split = None
    else:
        groups_for_split = groups
        labels_for_split = None
        target_for_split = target_values
    split, gates, attempts = _choose_split(task, labels_for_split, target_for_split, periods, groups_for_split, settings, seed)
    if not split:
        return None, _not_run(
            task,
            "auto",
            "无论按时间、集团还是固定种子切分，都无法同时满足发布门槛；未训练模型。",
            seed=seed,
            sample=sample,
            gates=gates,
            target=target.summary(),
            features=_feature_summary(dataset.features, {feature.name for feature in features}, reasons),
            warnings=warnings,
        )
    if attempts:
        split["gate_attempts"] = attempts
        split["fallback"] = split["mode"] if not attempts or attempts[-1].get("mode") != split["mode"] else None
    final_subject_rows = [dataset.subjects[index] for index in final_subjects]
    baseline_config = settings.get("baseline") if isinstance(settings.get("baseline"), Mapping) else {}
    persistence_name = data.text(baseline_config.get("persistence_feature"))
    exempt_features = {
        "sales_current_month",
        "previous_value",
        "last_value",
        "上期值",
    }
    if persistence_name:
        exempt_features.add(persistence_name)
    leakage = _leakage_check(
        features,
        final_subject_rows,
        list(range(len(final_subjects))),
        split,
        labels if task == "classify" else None,
        target_values if task == "regress" else None,
        exempt=exempt_features,
    )
    context = {
        "task": task,
        "seed": seed,
        "target": target,
        "features": features,
        "feature_summary": _feature_summary(dataset.features, {feature.name for feature in features}, reasons),
        "reasons": reasons,
        "subjects": final_subject_rows,
        "subject_indexes": final_subjects,
        "labels": labels,
        "target_values": target_values,
        "periods": periods,
        "groups": groups,
        "split": split,
        "gates": gates,
        "sample": sample,
        "warnings": warnings + dataset.warnings,
        "leakage": leakage,
        "raw_rows": [
            [feature.values.get(str(subject["subject_id"])) for feature in features]
            for subject in final_subject_rows
        ],
    }
    if leakage["flags"]:
        return None, _not_run(
            task,
            "auto",
            "检测到单个特征可几乎完全复现目标，疑似目标泄漏；未训练。",
            seed=seed,
            sample=sample,
            gates=gates,
            target=target.summary(),
            features=context["feature_summary"],
            warnings=warnings + [f"泄漏风险：{flag['feature']}（{flag['detail']}）" for flag in leakage["flags"]],
            code="target_leakage_detected",
        )
    return context, None


def _feature_row_missing(features: Sequence[data.Feature], subject: Mapping[str, Any]) -> float:
    if not features:
        return 1.0
    missing = 0
    for feature in features:
        value = feature.values.get(str(subject["subject_id"]))
        if value is None or value == "" or value == frozenset():
            missing += 1
    return missing / len(features)


def _leakage_check(
    features: Sequence[data.Feature],
    subjects: Sequence[Mapping[str, Any]],
    included: Sequence[int],
    split: Mapping[str, Any],
    labels: Sequence[str] | None,
    target_values: Sequence[float] | None,
    exempt: set[str] | None = None,
) -> dict[str, Any]:
    flags = []
    train = split.get("train_index") or []
    exempt = exempt or set()
    if not train:
        return {"flags": flags, "note": "未做泄漏检查：训练索引为空"}
    for feature in features:
        if feature.name in exempt:
            continue
        feature_values = {
            int(index): feature.values.get(str(subjects[int(index)]["subject_id"]))
            for index in train
        }
        values = [feature_values[int(index)] for index in train]
        if feature.kind == "numeric":
            numbers = [algos.finite_number(value) for value in values]
            if any(number is None for number in numbers):
                continue
            if labels is not None and len(set(labels)) == 2:
                try:
                    positive = sorted(set(labels))[1]
                    binary = [1 if labels[index] == positive else 0 for index in train]
                    auc = float(algos.roc_auc_score(binary, numbers))
                    if auc >= 0.999 or auc <= 0.001:
                        flags.append({"feature": feature.name, "detail": f"单特征 AUC={auc:.3f}", "kind": "classification"})
                except (ValueError, TypeError):
                    pass
            elif target_values is not None and len(set(numbers)) >= 2:
                try:
                    correlation = float(abs(algos.np.corrcoef(numbers, [target_values[index] for index in train])[0, 1]))
                    if correlation >= 0.999:
                        flags.append({"feature": feature.name, "detail": f"单特征相关系数={correlation:.3f}", "kind": "regression"})
                except (ValueError, TypeError):
                    pass
        elif feature.kind == "categorical" and labels is not None:
            mapping: dict[str, set[str]] = defaultdict(set)
            for index in train:
                value = feature_values[int(index)]
                if value is None:
                    continue
                mapping[data.text(value)].add(labels[index])
            if len(mapping) >= 2 and all(len(found) == 1 for found in mapping.values()):
                flags.append({"feature": feature.name, "detail": "每个类别只对应一个目标类别", "kind": "classification"})
    return {"flags": flags, "note": "训练折上的单特征泄漏筛查；规则是保守提示，不代替业务确认"}


def _align_proba(proba: Any, model_classes: Sequence[Any], labels: Sequence[str]) -> Any:
    if proba is None:
        return None
    import numpy as np

    array = np.asarray(proba, dtype=float)
    if array.ndim != 2:
        return None
    order = [list(map(str, model_classes)).index(label) for label in labels if str(label) in list(map(str, model_classes))]
    if len(order) != len(labels):
        return None
    return array[:, order]


def _fit_supervised(
    context: Mapping[str, Any],
    kind: str,
    params: Mapping[str, Any],
    seed: int,
    *,
    scale: bool,
) -> dict[str, Any]:
    features = list(context["features"])
    raw = list(context["raw_rows"])
    split = context["split"]
    train_index = [int(index) for index in split["train_index"]]
    test_index = [int(index) for index in split["test_index"]]
    builder = algos.MatrixBuilder(_matrix_specs(features), scale=scale, max_levels=12, min_level_count=2).fit([raw[index] for index in train_index])
    x_train = builder.transform([raw[index] for index in train_index])
    x_test = builder.transform([raw[index] for index in test_index])
    if x_train.shape[1] == 0:
        raise data.ModelingDataError("训练折没有可用的数值设计列，未训练。", code="no_design_columns")
    if context["task"] == "classify":
        y_train = [context["labels"][index] for index in train_index]
        y_test = [context["labels"][index] for index in test_index]
    else:
        y_train = [context["target_values"][index] for index in train_index]
        y_test = [context["target_values"][index] for index in test_index]
    model = algos.make_model(kind, params, seed)
    model.fit(x_train, y_train)
    predicted = [str(value) for value in model.predict(x_test)] if context["task"] == "classify" else [float(value) for value in model.predict(x_test)]
    proba = None
    if context["task"] == "classify":
        raw_proba = algos.predicted_proba(model, x_test, list(model.classes_))
        proba = _align_proba(raw_proba, list(model.classes_), list(model.classes_))
    return {
        "model": model,
        "builder": builder,
        "x_train": x_train,
        "x_test": x_test,
        "y_train": y_train,
        "y_test": y_test,
        "predicted": predicted,
        "proba": proba,
        "train_index": train_index,
        "test_index": test_index,
    }


def _cv_select(
    context: Mapping[str, Any],
    kind: str,
    task: str,
    seed: int,
    *,
    scale: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    features = list(context["features"])
    raw = list(context["raw_rows"])
    split = context["split"]
    train_index = [int(index) for index in split["train_index"]]
    labels = context.get("labels") if task == "classify" else None
    values = context.get("target_values") if task == "regress" else None
    y_train = [labels[index] for index in train_index] if task == "classify" else [values[index] for index in train_index]
    groups = [context["groups"][index] for index in train_index]
    periods = [context["periods"][index] for index in train_index]
    folds, cv_mode = algos.cv_splits(len(train_index), y_train, task=task, groups=groups, periods=periods, seed=seed)
    if len(folds) < 2:
        grid = algos.parameter_grid(kind, settings=context.get("validation_settings") or {})
        selected = dict(grid[0])
        return (
            {
                "mode": cv_mode,
                "status": "skipped",
                "note": "训练样本不足以形成至少两折，未做参数选择；采用默认参数。",
                "selected_params": selected,
                "table": [],
            },
            selected,
        )
    grid = algos.parameter_grid(kind, settings=context.get("validation_settings") or {})
    table: list[dict[str, Any]] = []
    best: tuple[float, dict[str, Any]] | None = None
    for params in grid:
        scores: list[float] = []
        baseline_scores: list[float] = []
        for train_part, validation_part in folds:
            fold_builder = algos.MatrixBuilder(_matrix_specs(features), scale=scale, max_levels=12, min_level_count=2).fit([raw[train_index[int(index)]] for index in train_part])
            x_fold_train = fold_builder.transform([raw[train_index[int(index)]] for index in train_part])
            x_fold_validation = fold_builder.transform([raw[train_index[int(index)]] for index in validation_part])
            if x_fold_train.shape[1] == 0:
                continue
            y_fold_train = [y_train[int(index)] for index in train_part]
            y_fold_validation = [y_train[int(index)] for index in validation_part]
            model = algos.make_model(kind, params, seed)
            try:
                model.fit(x_fold_train, y_fold_train)
            except ValueError:
                continue
            if task == "classify":
                predictions = [str(value) for value in model.predict(x_fold_validation)]
                scores.append(float(algos.balanced_accuracy_score(y_fold_validation, predictions)))
                majority = Counter(y_fold_train).most_common(1)[0][0]
                baseline_scores.append(float(algos.balanced_accuracy_score(y_fold_validation, [majority] * len(y_fold_validation))))
            else:
                predictions = [float(value) for value in model.predict(x_fold_validation)]
                errors = [abs(predictions[position] - y_fold_validation[position]) for position in range(len(predictions))]
                scores.append(-_mean(errors))
                fill = algos.median(y_fold_train)
                baseline_scores.append(-_mean([abs(fill - value) for value in y_fold_validation]))
        if not scores:
            continue
        mean_score = _mean(scores)
        table.append(
            {
                "params": dict(params),
                "folds": len(scores),
                "mean_score": mean_score,
                "std_score": algos.standard_deviation(scores),
                "baseline_mean_score": _mean(baseline_scores) if baseline_scores else None,
                "scores": scores,
            }
        )
        if best is None or mean_score > best[0]:
            best = (mean_score, dict(params))
    if best is None:
        grid = algos.parameter_grid(kind, settings=context.get("validation_settings") or {})
        selected = dict(grid[0])
        return (
            {
                "mode": cv_mode,
                "status": "failed",
                "note": "交叉验证折无法训练，采用默认参数。",
                "selected_params": selected,
                "table": table,
            },
            selected,
        )
    selected = best[1]
    selected_row = next((row for row in table if row["params"] == selected), None)
    return (
        {
            "mode": cv_mode,
            "status": "ok",
            "metric": "balanced_accuracy" if task == "classify" else "mae",
            "selected_params": selected,
            "table": table,
            "best_mean_score": selected_row.get("mean_score") if selected_row else None,
            "best_std_score": selected_row.get("std_score") if selected_row else None,
            "baseline_mean_score": selected_row.get("baseline_mean_score") if selected_row else None,
        },
        selected,
    )


def _feature_effects(
    model: Any,
    kind: str,
    builder: algos.MatrixBuilder,
    x_train: Any,
    y_train: Sequence[Any],
    task: str,
    seed: int,
) -> list[dict[str, Any]]:
    names = list(builder.names)
    if hasattr(model, "coef_"):
        coefficients = model.coef_
        if getattr(coefficients, "ndim", 1) > 1:
            coefficients = coefficients[0]
        ordered = sorted(zip(names, [float(value) for value in coefficients]), key=lambda pair: -abs(pair[1]))
        return [
            {"feature": name, "standardised_coefficient": value, "direction": "正向" if value >= 0 else "负向"}
            for name, value in ordered[:12]
        ]
    if hasattr(model, "feature_importances_"):
        ordered = sorted(zip(names, [float(value) for value in model.feature_importances_]), key=lambda pair: -pair[1])
        return [{"feature": name, "importance": value} for name, value in ordered[:12]]
    try:
        from sklearn.inspection import permutation_importance

        scoring = "balanced_accuracy" if task == "classify" else "neg_mean_absolute_error"
        result = permutation_importance(model, x_train, y_train, scoring=scoring, n_repeats=5, random_state=seed, n_jobs=1)
        ordered = sorted(zip(names, result.importances_mean, result.importances_std), key=lambda pair: -pair[1])
        return [
            {"feature": name, "permutation_importance": float(mean_value), "std": float(std_value)}
            for name, mean_value, std_value in ordered[:12]
        ]
    except (ValueError, TypeError, ImportError):
        return []


def _baseline_label_predictions(y_train: Sequence[str], size: int) -> list[str]:
    majority = Counter(y_train).most_common(1)[0][0]
    return [majority] * size


def _rule_baseline(
    context: Mapping[str, Any],
    settings: Mapping[str, Any],
    test_index: Sequence[int],
    labels: Sequence[str],
) -> dict[str, Any] | None:
    baseline = settings.get("baseline") if isinstance(settings.get("baseline"), Mapping) else {}
    rule = baseline.get("rule") if isinstance(baseline.get("rule"), Mapping) else None
    if not isinstance(rule, Mapping):
        return None
    feature_name = data.text(rule.get("feature"))
    feature = next((item for item in context["features"] if item.name == feature_name), None)
    if feature is None or feature.kind != "numeric":
        return None
    threshold = algos.finite_number(rule.get("threshold"))
    if threshold is None:
        return None
    operator = data.text(rule.get("operator") or ">=")
    positive = data.text(rule.get("positive_label")) or data.text(_positive_label(settings))
    classes = sorted(set(labels))
    if not positive:
        positive = classes[1] if len(classes) == 2 else ""
    if positive not in classes:
        return None
    other_labels = [label for label in classes if label != positive]
    if not other_labels:
        return None
    negative = data.text(rule.get("negative_label")) or other_labels[0]
    predictions = []
    missing = 0
    operations = {
        ">=": lambda value: value >= threshold,
        ">": lambda value: value > threshold,
        "<=": lambda value: value <= threshold,
        "<": lambda value: value < threshold,
        "==": lambda value: value == threshold,
    }
    compare = operations.get(operator)
    if compare is None:
        return None
    for context_index in test_index:
        subject = context["subjects"][int(context_index)]
        value = algos.finite_number(feature.values.get(str(subject["subject_id"])))
        if value is None:
            missing += 1
            predictions.append(negative)
        else:
            predictions.append(positive if compare(value) else negative)
    return {
        "rule": {
            "feature": feature_name,
            "operator": operator,
            "threshold": threshold,
            "positive_label": positive,
            "negative_label": negative,
        },
        "missing_used_negative": missing,
        "predictions": predictions,
    }


def _subgroup_errors(
    context: Mapping[str, Any],
    predicted: Sequence[float],
    actual: Sequence[float],
    baseline: Sequence[float],
    dimension: str,
    test_index: Sequence[int],
) -> list[dict[str, Any]]:
    groups: dict[str, list[int]] = defaultdict(list)
    test_position = {int(context_index): position for position, context_index in enumerate(test_index)}
    for context_index, subject in enumerate(context["subjects"]):
        profile = subject.get("profile") or {}
        value = data.text(profile.get(dimension) or profile.get(dimension + "_name"))
        if value and context_index in test_position:
            groups[value].append(test_position[context_index])
    result = []
    for value, positions in sorted(groups.items()):
        if len(positions) < 5:
            continue
        model_mae = _mean([abs(predicted[index] - actual[index]) for index in positions])
        baseline_mae = _mean([abs(baseline[index] - actual[index]) for index in positions])
        result.append(
            {
                "group": value,
                "n": len(positions),
                "model_mae": model_mae,
                "baseline_mae": baseline_mae,
                "gain": (baseline_mae - model_mae) / baseline_mae if baseline_mae else None,
            }
        )
    return result[:20]


def _run_supervised(
    dataset: data.Dataset,
    settings: Mapping[str, Any],
    task: str,
    method: str,
    seed: int,
) -> dict[str, Any]:
    context, failure = _prepare_supervised(dataset, settings, task, seed)
    if failure is not None:
        failure["method"] = method
        failure["method_label"] = _method_label(method)
        return _jsonable(failure)
    assert context is not None
    validation_settings = settings.get("validation") if isinstance(settings.get("validation"), Mapping) else {}
    context["validation_settings"] = validation_settings
    kind = method
    scale = kind in ("logistic", "ridge")
    cv, params = _cv_select(context, kind, task, seed, scale=scale)
    try:
        fitted = _fit_supervised(context, kind, params, seed, scale=scale)
    except data.ModelingDataError as exc:
        return _not_run(task, method, exc.reason, seed=seed, sample=context["sample"], gates=context["gates"], target=dataset.target.summary(), features=context["feature_summary"], warnings=context["warnings"], code=exc.code)
    entry = _entry(task, method, seed)
    entry["sample"] = context["sample"]
    entry["gates"] = context["gates"]
    entry["target"] = dataset.target.summary()
    entry["features"] = context["feature_summary"]
    entry["warnings"] = context["warnings"]
    split = dict(context["split"])
    split.pop("train_index", None)
    split.pop("test_index", None)
    entry["validation"] = {
        "split": split,
        "cv": cv,
        "selected_params": params,
        "leakage_check": context["leakage"],
        "preprocessing": "插补/编码/缩放/参数选择只在训练折拟合；最终留出只评一次",
    }
    labels = context["labels"]
    target_values = context["target_values"]
    actual = fitted["y_test"]
    predicted = fitted["predicted"]
    if task == "classify":
        assert labels is not None
        class_labels = sorted(set(labels))
        metrics = algos.classification_metrics(actual, predicted, fitted["proba"], class_labels, _positive_label(settings))
        baseline_predictions = _baseline_label_predictions(fitted["y_train"], len(actual))
        baseline_metrics = algos.classification_metrics(actual, baseline_predictions, None, class_labels, _positive_label(settings))
        baseline_name = "majority"
        chosen_baseline_metrics = baseline_metrics
        rule = _rule_baseline(context, settings, fitted["test_index"], labels)
        rule_output = None
        if rule:
            rule_metrics = algos.classification_metrics(actual, rule["predictions"], None, class_labels, _positive_label(settings))
            rule_output = {
                "rule": rule["rule"],
                "missing_used_negative": rule["missing_used_negative"],
                "metrics": rule_metrics,
            }
            if (
                rule_metrics.get("balanced_accuracy") is not None
                and (
                    chosen_baseline_metrics.get("balanced_accuracy") is None
                    or rule_metrics["balanced_accuracy"] > chosen_baseline_metrics["balanced_accuracy"]
                )
            ):
                baseline_name = "rule"
                chosen_baseline_metrics = rule_metrics
        gain = None
        if metrics.get("balanced_accuracy") is not None and chosen_baseline_metrics.get("balanced_accuracy") is not None:
            gain = metrics["balanced_accuracy"] - chosen_baseline_metrics["balanced_accuracy"]
        min_gain = float(validation_settings.get("min_gain_balanced_accuracy", 0.05))
        min_auc = float(validation_settings.get("min_roc_auc", 0.55))
        auc = metrics.get("roc_auc") if metrics.get("roc_auc") is not None else metrics.get("roc_auc_ovr_macro")
        entry["validation"]["holdout"] = {
            "n": len(actual),
            "metrics": metrics,
            "majority_baseline": baseline_metrics,
            "rule_baseline": rule_output,
            "best_simple_baseline": baseline_name,
            "baseline": chosen_baseline_metrics,
            "gain_balanced_accuracy": gain,
            "min_gain": min_gain,
            "min_roc_auc": min_auc,
        }
        entry["validation"]["baseline_predictions_kind"] = baseline_name
        entry["validation"]["feature_effects"] = _feature_effects(fitted["model"], kind, fitted["builder"], fitted["x_train"], fitted["y_train"], task, seed)
        entry["limits"] = _supervised_limits(task, entry["validation"]["split"], status=None)
        cv_mean = cv.get("best_mean_score")
        cv_baseline = cv.get("baseline_mean_score")
        cv_gain = (cv_mean - cv_baseline) if cv_mean is not None and cv_baseline is not None else None
        if gain is None or gain < min_gain:
            entry["status"] = STATUS_REJECTED
            entry["reason"] = (
                f"留出集平衡准确率 {_fmt(metrics.get('balanced_accuracy'))} 未比简单基线（{baseline_name}，{_fmt(chosen_baseline_metrics.get('balanced_accuracy'))}）高出 {min_gain:.2f}，不发布类别判定。"
                if metrics.get("balanced_accuracy") is not None and chosen_baseline_metrics.get("balanced_accuracy") is not None
                else "留出集无法计算平衡准确率，不发布类别判定。"
            )
        elif auc is not None and auc < min_auc:
            entry["status"] = STATUS_REJECTED
            entry["reason"] = f"留出集 ROC-AUC {_fmt(auc)} 低于 {min_auc:.2f}，区分力不足，不发布类别判定。"
        elif cv_gain is not None and (cv_gain < 0.02 or (cv.get("best_std_score") or 0) > 0.2):
            entry["status"] = STATUS_EXPLORE
            entry["adoptable"] = False
            entry["reason"] = (
                f"留出集优于简单基线，但训练折交叉验证增益 {cv_gain:.3f} 或波动不足/不稳定；仅作探索，不发布逐企类别。"
            )
        else:
            entry["status"] = STATUS_VALIDATED
            entry["adoptable"] = True
            entry["reason"] = (
                f"最终留出集平衡准确率 {_fmt(metrics.get('balanced_accuracy'))}，简单基线（{baseline_name}）{_fmt(chosen_baseline_metrics.get('balanced_accuracy'))}，AUC {_fmt(auc)}；仅适用于样本和期间覆盖范围。"
            )
        entry["limits"] = _supervised_limits(task, entry["validation"]["split"], status=entry["status"])
    else:
        assert target_values is not None
        actual_numbers = [float(value) for value in actual]
        predicted_numbers = [float(value) for value in predicted]
        metrics = algos.regression_metrics(actual_numbers, predicted_numbers)
        fill = algos.median(fitted["y_train"])
        median_predictions = [fill] * len(actual_numbers)
        baselines = {
            "training_median": {
                "predictions": "训练目标中位数",
                **algos.regression_metrics(actual_numbers, median_predictions),
            }
        }
        persistence_name = _persistence_feature(context, settings)
        persistence = _persistence_baseline(context, fitted["test_index"], persistence_name, fill)
        persistence_predictions = median_predictions
        if persistence:
            persistence_predictions = persistence.pop("_predictions", median_predictions)
            baselines["persistence"] = persistence
        baseline_name = min(baselines, key=lambda name: baselines[name]["mae"] if baselines[name].get("mae") is not None else float("inf"))
        baseline_row = baselines[baseline_name]
        baseline_predictions = persistence_predictions if baseline_name == "persistence" else median_predictions
        gain = None
        if metrics.get("mae") is not None and baseline_row.get("mae"):
            gain = (baseline_row["mae"] - metrics["mae"]) / baseline_row["mae"]
        head_gain = _head_gain(actual_numbers, predicted_numbers, baseline_predictions, float(validation_settings.get("head_fraction", 0.05)))
        min_gain = float(validation_settings.get("min_gain_mae_relative", 0.05))
        entry["validation"]["holdout"] = {
            "n": len(actual_numbers),
            "metrics": metrics,
            "baselines": baselines,
            "best_simple_baseline": baseline_name,
            "gain_relative_mae": gain,
            "head_excluded_gain": head_gain,
            "min_gain": min_gain,
        }
        entry["validation"]["subgroup_errors"] = _subgroup_errors(
            context,
            predicted_numbers,
            actual_numbers,
            baseline_predictions,
            "industry",
            fitted["test_index"],
        )
        entry["validation"]["feature_effects"] = _feature_effects(fitted["model"], kind, fitted["builder"], fitted["x_train"], fitted["y_train"], task, seed)
        entry["limits"] = _supervised_limits(task, entry["validation"]["split"], status=None)
        if gain is None or gain < min_gain:
            entry["status"] = STATUS_REJECTED
            entry["reason"] = (
                f"留出集 MAE {metrics.get('mae'):.2f} {dataset.target.unit or ''} 未比简单基线（{baseline_name}，{baseline_row.get('mae'):.2f}）改善 {min_gain:.0%}，不发布逐企估值。"
                if metrics.get("mae") is not None and baseline_row.get("mae") is not None
                else "留出集无法计算可用误差，不发布逐企估值。"
            )
        elif head_gain is not None and head_gain < min_gain:
            entry["status"] = STATUS_EXPLORE
            entry["adoptable"] = False
            entry["reason"] = (
                f"整体 MAE 改善 {gain:.0%}，但剔除头部 {validation_settings.get('head_fraction', 0.05):.0%} 大客户后仅 {head_gain:.0%}；改善主要来自个别头部企业，不发布逐企估值。"
            )
        else:
            entry["status"] = STATUS_VALIDATED
            entry["adoptable"] = True
            entry["reason"] = (
                f"最终留出集 MAE {metrics.get('mae'):.2f} {dataset.target.unit or ''}，较简单基线（{baseline_name}）改善 {gain:.0%}；仅适用于同口径同期间范围。"
            )
        entry["limits"] = _supervised_limits(task, entry["validation"]["split"], status=entry["status"])
    return _jsonable(entry)


def _positive_label(settings: Mapping[str, Any]) -> str | None:
    target = settings.get("target") if isinstance(settings.get("target"), Mapping) else {}
    value = data.text(target.get("positive_label"))
    return value or None


def _persistence_feature(context: Mapping[str, Any], settings: Mapping[str, Any]) -> str | None:
    baseline = settings.get("baseline") if isinstance(settings.get("baseline"), Mapping) else {}
    name = data.text(baseline.get("persistence_feature"))
    if name:
        return name
    names = {feature.name for feature in context["features"]}
    for candidate in ("sales_current_month", "previous_value", "last_value", "上期值"):
        if candidate in names:
            return candidate
    return None


def _persistence_baseline(
    context: Mapping[str, Any],
    test_index: Sequence[int],
    feature_name: str | None,
    fill: float,
) -> dict[str, Any] | None:
    if not feature_name:
        return None
    feature = next((item for item in context["features"] if item.name == feature_name), None)
    if feature is None or feature.kind != "numeric":
        return None
    predictions = []
    missing = 0
    for position, original_index in enumerate(test_index):
        subject = context["subjects"][int(original_index)]
        value = algos.finite_number(feature.values.get(str(subject["subject_id"])))
        if value is None:
            missing += 1
            value = fill
        predictions.append(float(value))
    actual = [float(context["target_values"][index]) for index in test_index]
    result = {
        "predictions": "沿用特征值",
        "feature": feature_name,
        "missing_used_median": missing,
        **algos.regression_metrics(actual, predictions),
        "_predictions": predictions,
    }
    return result


def _head_gain(actual: Sequence[float], predicted: Sequence[float], baseline: Sequence[float], fraction: float) -> float | None:
    if len(actual) < 5:
        return None
    ordered = sorted(range(len(actual)), key=lambda index: actual[index], reverse=True)
    head = max(1, int(round(len(actual) * min(0.2, max(0.01, fraction)))))
    rest = ordered[head:]
    if not rest:
        return None
    model_mae = _mean([abs(predicted[index] - actual[index]) for index in rest])
    baseline_mae = _mean([abs(baseline[index] - actual[index]) for index in rest])
    return (baseline_mae - model_mae) / baseline_mae if baseline_mae else None


def _supervised_limits(task: str, split: Mapping[str, Any], status: str | None) -> list[str]:
    limits = [
        "样本按已确权独立主体计；没有把岗位、门店或企业月记录当作独立客户。",
        "目标缺失/历史未知未填补；未知不是零，也不当反例。",
        "插补、编码、缩放和参数选择只在训练折内拟合；最终留出只评一次。",
        "特征差异不等同因果；不向训练特征值域和样本覆盖范围之外外推。",
    ]
    if split.get("mode") == "group":
        limits.append("按可核实集团分组留出；用户自定义重叠营销客群没有当作集团 ID。")
    elif split.get("mode") == "time":
        limits.append("训练期严格早于最终留出期；时间切分不能解释为自然实验。")
    elif split.get("mode") == "random":
        limits.append("固定种子随机切分；不能替代按集团留出的新组织泛化检验。")
    if task == "classify":
        limits.append("未标注企业不由模型回填类别或客户角色；类别判定不是采购意向事实。")
    else:
        limits.append("回归误差只在同一业务定义、单位和期间内可比；不输出企业总营收或成交额估值。")
    if status in (STATUS_EXPLORE, STATUS_REJECTED):
        limits.append("未通过验证门槛，不发布逐企类别判定或逐企估值。")
    return limits


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _methods_for(task: str, settings: Mapping[str, Any], dataset: data.Dataset | None) -> tuple[list[str], str | None]:
    raw_methods = settings.get("methods")
    if raw_methods is not None:
        if not isinstance(raw_methods, (list, tuple)) or not raw_methods:
            return [], "methods 必须是非空数组。"
        methods = [_normalise_method(value) for value in raw_methods]
    else:
        method = _normalise_method(settings.get("method") or "auto")
        if method == "auto":
            if task == "cluster":
                numeric = all(feature.kind == "numeric" for feature in (dataset.features if dataset else []))
                method = "kmeans" if numeric else "gower_kmedoids"
            elif task == "association":
                method = "fp_growth"
            elif task == "classify":
                method = "logistic"
            else:
                method = "ridge"
        methods = [method]
    for method in methods:
        if method not in METHODS:
            return [], f"未知方法 {method}；可用方法：{', '.join(METHODS)}。"
        if METHODS[method][0] != task:
            return [], f"方法 {method} 属于 {METHODS[method][0]} 任务，与 task={task} 不一致。"
    return methods, None


def evaluate(report: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], settings: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Run explicitly configured models and return honest status entries."""
    if settings is None:
        return []
    if not isinstance(settings, Mapping):
        return [_not_run("none", "none", "建模设置为空或格式错误；未运行。")]
    if not settings:
        return []
    task = _normalise_task(settings.get("task"))
    seed = _seed(settings)
    if task not in ("cluster", "association", "classify", "regress", "none"):
        return [_not_run("none", "none", f"未知建模任务：{settings.get('task')}；未运行。", seed=seed)]
    if task == "none":
        return [
            _not_run(
                "none",
                "none",
                "任务为仅概览/不建模；不训练模型。只有明确选择分群、组合、分类或回归才启动。",
                seed=seed,
            )
        ]
    if algos is None:
        return [_not_run(task, "auto", "未安装 sklearn/scipy/numpy，无法运行模型；未用替代结果。", seed=seed)]
    try:
        _authorize(settings)
        dataset_settings = dict(settings)
        if task in ("cluster", "association"):
            dataset_settings.pop("target", None)
        dataset = data.build_dataset(report or {}, rows or [], dataset_settings)
        if task in ("cluster", "association"):
            _default_unsupervised_features(dataset, settings, task)
        methods, method_error = _methods_for(task, settings, dataset)
        if method_error:
            return [_not_run(task, "auto", method_error, seed=seed)]
        if task in ("classify", "regress"):
            excluded, availability, warnings = data.target_availability_check(
                dataset,
                dataset.target,
                settings.get("features") if isinstance(settings.get("features"), Mapping) else {},
            ) if dataset.target is not None else ({}, {}, [])
            dataset.warnings.extend(warnings)
            if dataset.target is not None and availability:
                dataset.target.meta["feature_availability"] = availability
            if dataset.target is not None and excluded:
                dataset.sample["feature_availability_excluded"] = excluded
        results = []
        for method in methods:
            if task == "cluster":
                result = _run_cluster(dataset, settings, method, seed)
            elif task == "association":
                result = _run_association(dataset, settings, method, seed)
            else:
                result = _run_supervised(dataset, settings, task, method, seed)
            results.append(result)
        return [_jsonable(result) for result in results]
    except data.ModelingDataError as exc:
        return [
            _not_run(
                task,
                _normalise_method(settings.get("method") or "auto") if task else "auto",
                exc.reason,
                seed=seed,
                code=exc.code,
            )
        ]
    except Exception as exc:  # pragma: no cover - defensive boundary
        detail = traceback.format_exc()[-900:].replace("\n", " ") if settings.get("debug") else ""
        return [
            _not_run(
                task,
                _normalise_method(settings.get("method") or "auto") if task else "auto",
                f"建模执行失败（{type(exc).__name__}），未输出模型结果。"
                + (f" 调试信息：{detail}" if detail else ""),
                seed=seed,
                code="modeling_exception",
            )
        ]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _read_json(path: str | os.PathLike[str]) -> Any:
    with Path(path).open(encoding="utf-8-sig") as stream:
        return json.load(stream)


def _write_json(path: str | os.PathLike[str], value: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = __import__("tempfile").mkstemp(dir=target.parent, prefix=".modeling-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(_jsonable(value), stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _file_allowlist(settings: Mapping[str, Any], allowed: Sequence[str]) -> list[str]:
    permitted = {str(Path(value).expanduser().resolve()) for value in allowed}
    candidates: list[Mapping[str, Any]] = []
    for spec in data.as_list(settings.get("files")):
        if isinstance(spec, Mapping):
            candidates.append(spec)
    target = settings.get("target")
    if isinstance(target, Mapping):
        candidates.append(target)
    features = settings.get("features") if isinstance(settings.get("features"), Mapping) else {}
    for key in ("local_columns", "mcp_evidence", "mcp_topics", "profile_fields"):
        for spec in data.as_list(features.get(key)):
            if isinstance(spec, Mapping):
                candidates.append(spec)
    errors = []
    for spec in candidates:
        if not spec.get("path"):
            continue
        path = Path(str(spec["path"])).expanduser().resolve()
        if permitted and str(path) in permitted:
            continue
        if not permitted:
            errors.append(f"未提供 --allow-file；拒绝读取本地文件 {path.name}。")
        else:
            errors.append(f"本地文件未在 CLI 允许清单内：{path.name}。")
    return errors


def _self_check() -> list[dict[str, Any]]:
    """Deterministic synthetic smoke fixture; never customer data."""
    import numpy as np

    rng = np.random.default_rng(DEFAULT_SEED)
    n = 240
    rows = []
    profiles = []
    mappings = []
    for index in range(n):
        subject_id = f"sub_selfcheck_{index + 1:04d}"
        cluster = index % 3
        annual_sales = float(round(math.exp(rng.normal(9.2 + cluster * 0.35, 0.45)), 2))
        employees = int(max(5, round(annual_sales / 80 + rng.normal(0, 12))))
        contract_amount = float(round(annual_sales * (0.08 + 0.02 * cluster) + rng.normal(0, 400), 2))
        channel = ["直销", "经销", "电商"][cluster]
        region = ["华东", "华南", "华北"][index % 3]
        blob = [[0.0, 0.0, 0.0], [8.0, 0.0, 0.0], [0.0, 8.0, 0.0]][cluster]
        blob_x = round(blob[0] + float(rng.normal(0, 0.55)), 3)
        blob_y = round(blob[1] + float(rng.normal(0, 0.55)), 3)
        blob_z = round(blob[2] + float(rng.normal(0, 0.55)), 3)
        tags = ["打样", "定制", "批量"] if cluster == 0 else ["标品", "批发"] if cluster == 1 else ["跨境", "代工"]
        growth_score = 0.45 * math.log1p(annual_sales) + (0.8 if channel == "电商" else 0.2 if channel == "经销" else 0.0) + rng.normal(0, 0.8)
        growth_label = "增长" if growth_score > 5.15 else "未增长"
        next_year_sales = float(round(80 + 1.1 * annual_sales + 0.4 * employees + rng.normal(0, 1200), 2))
        period = "2024" if index < 140 else "2025"
        group = f"G{index % 12 + 1:02d}"
        rows.append(
            {
                "row_id": f"row_{index + 1}",
                "source_row_number": index + 1,
                "enterprise_name": f"合成企业{index + 1:03d}",
                "social_credit_code": f"SYN{index + 1:013d}",
                "local": {
                    "annual_sales": annual_sales,
                    "employees": employees,
                    "contract_amount": contract_amount,
                    "blob_x": blob_x,
                    "blob_y": blob_y,
                    "blob_z": blob_z,
                    "channel": channel,
                    "region": region,
                    "tags": "，".join(tags),
                    "growth_label": growth_label,
                    "next_year_sales": next_year_sales,
                    "result_year": period,
                },
            }
        )
        profiles.append(
            {
                "subject_id": subject_id,
                "enterprise_name": f"合成企业{index + 1:03d}",
                "industry": ["通用设备制造", "批发业", "互联网零售"][cluster],
                "size": ["中型", "小型", "微型"][index % 3],
                "province": ["江苏", "广东", "浙江"][index % 3],
                "city": ["苏州", "深圳", "杭州"][index % 3],
                "group_id": group,
            }
        )
        mappings.append({"row_id": f"row_{index + 1}", "subject_id": subject_id, "status": "confirmed"})
    report = {"core_analysis": {"profiles": profiles, "mappings": mappings, "topics": [], "evidence": [], "coverage": []}}
    authorization = {"local_data": True, "target": True}
    common = {
        "seed": DEFAULT_SEED,
        "authorization": authorization,
        "files": [],
    }
    numeric_cluster = {
        **common,
        "task": "cluster",
        "method": "kmeans",
        "features": {"local_columns": [
            {"name": "blob_x", "column": "blob_x", "type": "numeric", "unit": "z"},
            {"name": "blob_y", "column": "blob_y", "type": "numeric", "unit": "z"},
            {"name": "blob_z", "column": "blob_z", "type": "numeric", "unit": "z"},
        ]},
    }
    gower_cluster = {
        **common,
        "task": "cluster",
        "method": "gower_kmedoids",
        "features": {"local_columns": [
            {"name": "annual_sales", "column": "annual_sales", "type": "numeric", "unit": "万元"},
            {"name": "employees", "column": "employees", "type": "numeric", "unit": "人"},
            {"name": "channel", "column": "channel", "type": "categorical"},
            {"name": "region", "column": "region", "type": "categorical"},
            {"name": "tags", "column": "tags", "type": "set"},
        ]},
    }
    hdbscan_cluster = {
        **common,
        "task": "cluster",
        "method": "hdbscan",
        "features": {"local_columns": [
            {"name": "blob_x", "column": "blob_x", "type": "numeric", "unit": "z"},
            {"name": "blob_y", "column": "blob_y", "type": "numeric", "unit": "z"},
            {"name": "blob_z", "column": "blob_z", "type": "numeric", "unit": "z"},
        ]},
    }
    association = {
        **common,
        "task": "association",
        "method": "fp_growth",
        "features": {"local_columns": [
            {"name": "channel", "column": "channel", "type": "categorical"},
            {"name": "region", "column": "region", "type": "categorical"},
            {"name": "tags", "column": "tags", "type": "set"},
        ]},
        "association": {"min_support_count": 20, "min_confidence": 0.55, "min_lift": 1.2},
    }
    common_classify = {
        **common,
        "task": "classify",
        "target": {
            "source": "local_column",
            "authorized": True,
            "column": "growth_label",
            "kind": "categorical",
            "definition": "下一年销售额增长类别（合成）",
            "unit": "类别",
            "time": {"kind": "column", "column": "result_year"},
            "positive_label": "增长",
        },
        "features": {
            "as_of": "2023-12-31T23:59:59Z",
            "local_columns": [
                {"name": "annual_sales", "column": "annual_sales", "type": "numeric", "unit": "万元"},
                {"name": "employees", "column": "employees", "type": "numeric", "unit": "人"},
                {"name": "channel", "column": "channel", "type": "categorical"},
                {"name": "region", "column": "region", "type": "categorical"},
                {"name": "tags", "column": "tags", "type": "set"},
            ],
        },
        "split": {"mode": "auto", "test_fraction": 0.25},
    }
    logistic = {**common_classify, "method": "logistic"}
    gbdt = {**common_classify, "method": "gradient_boosting"}
    common_regress = {
        **common,
        "task": "regress",
        "target": {
            "source": "local_column",
            "authorized": True,
            "column": "next_year_sales",
            "kind": "numeric",
            "definition": "下一年已核实销售额（合成，万元）",
            "unit": "万元",
            "time": {"kind": "column", "column": "result_year"},
        },
        "features": {
            "as_of": "2023-12-31T23:59:59Z",
            "local_columns": [
                {"name": "annual_sales", "column": "annual_sales", "type": "numeric", "unit": "万元"},
                {"name": "employees", "column": "employees", "type": "numeric", "unit": "人"},
                {"name": "contract_amount", "column": "contract_amount", "type": "numeric", "unit": "万元"},
                {"name": "channel", "column": "channel", "type": "categorical"},
                {"name": "region", "column": "region", "type": "categorical"},
            ],
        },
        "split": {"mode": "auto", "test_fraction": 0.25},
        "baseline": {"persistence_feature": "annual_sales"},
    }
    ridge = {**common_regress, "method": "ridge"}
    random_forest = {**common_regress, "method": "random_forest"}
    settings_list = [
        numeric_cluster,
        gower_cluster,
        hdbscan_cluster,
        association,
        logistic,
        gbdt,
        ridge,
        random_forest,
    ]
    results = []
    for settings in settings_list:
        for entry in evaluate(report, rows, settings):
            entry["synthetic"] = True
            results.append(entry)
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="存量客户画像建模；默认不训练，必须显式给出任务和授权。")
    parser.add_argument("--settings", help="建模设置 JSON")
    parser.add_argument("--report", help="标准报告 JSON（含 core_analysis）")
    parser.add_argument("--rows", help="输入行 JSON（含 row.local）")
    parser.add_argument("--output", help="模型结果 JSON 输出路径")
    parser.add_argument("--allow-file", action="append", default=[], help="允许建模读取的本地 CSV/XLSX 绝对路径，可重复")
    parser.add_argument("--self-check", action="store_true", help="运行固定种子的合成数据八方法自检，不接触客户数据")
    args = parser.parse_args(argv)
    if args.self_check:
        results = _self_check()
        if args.output:
            _write_json(args.output, {"synthetic": True, "seed": DEFAULT_SEED, "models": results})
        for result in results:
            print(f"{result.get('method')}: {result.get('status')} — {result.get('reason')}")
        return 0
    if not args.settings:
        parser.error("需要 --settings，或使用 --self-check")
    try:
        settings = _read_json(args.settings)
        report = _read_json(args.report) if args.report else {"core_analysis": {}}
        rows = _read_json(args.rows) if args.rows else []
    except (OSError, ValueError) as exc:
        print(f"不能读取输入 JSON：{exc}", file=sys.stderr)
        return 2
    if not isinstance(settings, Mapping):
        print("settings JSON 必须是对象。", file=sys.stderr)
        return 2
    allow_errors = _file_allowlist(settings, args.allow_file)
    if allow_errors:
        for error in allow_errors:
            print(error, file=sys.stderr)
        return 2
    results = evaluate(report, rows, settings)
    if args.output:
        _write_json(args.output, results)
    print(f"models={len(results)}")
    for result in results:
        print(f"{result.get('method')}: {result.get('status')} — {result.get('reason')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
