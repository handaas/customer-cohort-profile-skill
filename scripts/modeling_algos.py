"""Small, dependency-light algorithm helpers for cohort modeling.

The public entry point is :func:`modeling.evaluate`.  This module deliberately
contains no file I/O and no knowledge of the report wire format, so the
algorithms can be reviewed and exercised in isolation.

Only scikit-learn, scipy and numpy are used.  FP-Growth and Gower/K-Medoids are
implemented locally because the skill must stay runnable without mlxtend or
scikit-learn-extra.
"""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from itertools import combinations
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np
from sklearn.cluster import HDBSCAN, KMeans
from sklearn.metrics import (
    accuracy_score,
    adjusted_rand_score,
    average_precision_score,
    balanced_accuracy_score,
    confusion_matrix,
    f1_score,
    precision_recall_fscore_support,
    r2_score,
    roc_auc_score,
    silhouette_score,
)

_MISSING = object()


# ---------------------------------------------------------------------------
# Scalar and metric helpers
# ---------------------------------------------------------------------------


def finite_number(value: Any) -> float | None:
    """Return a finite float, never inventing a value for blank/text input."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, np.integer, np.floating)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[middle])
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def mean(values: Sequence[float]) -> float:
    return float(sum(values) / len(values)) if values else 0.0


def standard_deviation(values: Sequence[float]) -> float:
    if len(values) < 2:
        return 0.0
    centre = mean(values)
    return float(math.sqrt(sum((v - centre) ** 2 for v in values) / len(values)))


def regression_metrics(actual: Sequence[float], predicted: Sequence[float]) -> dict[str, Any]:
    if not actual:
        return {"n": 0, "mae": None, "rmse": None, "r2": None, "bias": None}
    errors = [predicted[i] - actual[i] for i in range(len(actual))]
    mae = sum(abs(error) for error in errors) / len(errors)
    rmse = math.sqrt(sum(error * error for error in errors) / len(errors))
    r2 = None
    if len(actual) >= 2:
        try:
            r2 = float(r2_score(list(actual), list(predicted)))
        except (ValueError, TypeError):
            r2 = None
    return {
        "n": len(actual),
        "mae": float(mae),
        "rmse": float(rmse),
        "r2": r2,
        "bias": float(mean(errors)),
    }


def classification_metrics(
    actual: Sequence[str],
    predicted: Sequence[str],
    scores: np.ndarray | None,
    labels: Sequence[str],
    positive_label: str | None = None,
) -> dict[str, Any]:
    label_list = [str(label) for label in labels]
    actual_list = [str(value) for value in actual]
    predicted_list = [str(value) for value in predicted]
    if len(label_list) < 2:
        return {"n": len(actual_list), "labels": label_list, "accuracy": None}
    precision, recall, f1, support = precision_recall_fscore_support(
        actual_list,
        predicted_list,
        labels=label_list,
        average=None,
        zero_division=0,
    )
    matrix = confusion_matrix(actual_list, predicted_list, labels=label_list)
    per_class = []
    for index, label in enumerate(label_list):
        per_class.append(
            {
                "label": label,
                "support": int(support[index]),
                "precision": float(precision[index]),
                "recall": float(recall[index]),
                "f1": float(f1[index]),
            }
        )
    result: dict[str, Any] = {
        "n": len(actual_list),
        "labels": label_list,
        "accuracy": float(accuracy_score(actual_list, predicted_list)),
        "balanced_accuracy": float(balanced_accuracy_score(actual_list, predicted_list)),
        "macro_f1": float(f1_score(actual_list, predicted_list, labels=label_list, average="macro", zero_division=0)),
        "per_class": per_class,
        "confusion_matrix": matrix.tolist(),
        "positive_label": positive_label,
    }
    if scores is not None and scores.size:
        try:
            if len(label_list) == 2:
                positive_index = label_list.index(positive_label) if positive_label in label_list else 1
                score = scores[:, positive_index]
                result["roc_auc"] = float(roc_auc_score([1 if v == label_list[positive_index] else 0 for v in actual_list], score))
                result["pr_auc"] = float(
                    average_precision_score(
                        [1 if v == label_list[positive_index] else 0 for v in actual_list], score
                    )
                )
            else:
                result["roc_auc_ovr_macro"] = float(
                    roc_auc_score(actual_list, scores, labels=label_list, multi_class="ovr", average="macro")
                )
        except (ValueError, TypeError):
            result["roc_auc"] = None
    return result


def predicted_proba(model: Any, matrix: np.ndarray, classes: Sequence[str]) -> np.ndarray | None:
    if hasattr(model, "predict_proba"):
        try:
            proba = np.asarray(model.predict_proba(matrix), dtype=float)
            if proba.ndim == 2:
                return proba
        except (ValueError, AttributeError):
            return None
    return None


def classification_accuracy(model: Any, matrix: np.ndarray, actual: Sequence[str]) -> float:
    predicted = [str(value) for value in model.predict(matrix)]
    return float(accuracy_score([str(value) for value in actual], predicted))


# ---------------------------------------------------------------------------
# Matrix construction: fit only on the rows supplied by the caller
# ---------------------------------------------------------------------------


class MatrixBuilder:
    """Turn raw feature rows into a numeric design matrix.

    ``fit`` is always called with training rows only (for supervised learning)
    or all useable rows (for unsupervised exploration).  ``transform`` never
    peeks at held-out values: medians, modes, category lists and scaling
    statistics all come from the fitted rows.
    """

    def __init__(
        self,
        specs: Sequence[Mapping[str, Any]],
        *,
        scale: bool = False,
        max_levels: int = 12,
        min_level_count: int = 2,
        include_sets: bool = True,
    ) -> None:
        self.specs = list(specs)
        self.scale = scale
        self.max_levels = max(2, int(max_levels))
        self.min_level_count = max(1, int(min_level_count))
        self.include_sets = include_sets
        self.numeric_stats: dict[int, dict[str, Any]] = {}
        self.category_stats: dict[int, dict[str, Any]] = {}
        self.set_stats: dict[int, dict[str, Any]] = {}
        self.used: list[dict[str, Any]] = []
        self.names: list[str] = []
        self._fitted = False

    def fit(self, rows: Sequence[Sequence[Any]]) -> "MatrixBuilder":
        self.numeric_stats = {}
        self.category_stats = {}
        self.set_stats = {}
        self.used = []
        self.names = []
        for index, spec in enumerate(self.specs):
            kind = spec.get("kind")
            observed = [row[index] for row in rows if row[index] is not None]
            if kind == "numeric":
                values = [finite_number(value) for value in observed]
                values = [value for value in values if value is not None]
                if not observed:
                    self.used.append({"spec": spec, "used": False, "reason": "全部缺失"})
                    continue
                if not values:
                    self.used.append({"spec": spec, "used": False, "reason": "没有可解析数值"})
                    continue
                fill = median(values)
                filled = [value if value is not None else fill for value in values]
                centre = mean(filled) if self.scale else 0.0
                spread = standard_deviation(filled) if self.scale else 1.0
                if self.scale and spread == 0:
                    self.used.append({"spec": spec, "used": False, "reason": "训练行为常量"})
                    continue
                if not self.scale and max(filled) == min(filled):
                    self.used.append({"spec": spec, "used": False, "reason": "训练行为常量"})
                    continue
                stats = {"median": fill, "mean": centre, "std": spread, "columns": [len(self.names)]}
                self.numeric_stats[index] = stats
                self.names.append(str(spec["name"]))
                self.used.append({"spec": spec, "used": True})
            elif kind == "categorical":
                clean = [str(value).strip() for value in observed if str(value).strip()]
                if not clean:
                    self.used.append({"spec": spec, "used": False, "reason": "全部缺失"})
                    continue
                counts = Counter(clean)
                if len(counts) < 2:
                    # A single category cannot distinguish training rows.  Keep
                    # it out of the design matrix, but record the fact.
                    self.used.append({"spec": spec, "used": False, "reason": "训练行只有一个类别"})
                    continue
                ordered = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
                levels = [label for label, count in ordered[: self.max_levels] if count >= self.min_level_count]
                if not levels:
                    levels = [ordered[0][0]]
                include_other = len(counts) > len(levels)
                categories = list(levels) + (["__other__"] if include_other else [])
                mode = ordered[0][0]
                columns = list(range(len(self.names), len(self.names) + len(categories)))
                self.category_stats[index] = {
                    "categories": categories,
                    "levels": set(levels),
                    "mode": mode,
                    "other": include_other,
                    "columns": columns,
                }
                self.names.extend([f"{spec['name']}={category}" for category in categories])
                self.used.append({"spec": spec, "used": True})
            elif kind == "set" and self.include_sets:
                frequencies = Counter()
                present = 0
                for value in observed:
                    if isinstance(value, str):
                        items = {part.strip() for part in value.split("|") if part.strip()}
                    else:
                        items = {str(part).strip() for part in value if str(part).strip()}
                    if items:
                        present += 1
                        frequencies.update(items)
                if not frequencies:
                    self.used.append({"spec": spec, "used": False, "reason": "全部缺失或为空集合"})
                    continue
                ordered = sorted(frequencies.items(), key=lambda pair: (-pair[1], pair[0]))
                levels = [label for label, count in ordered[: self.max_levels] if count >= self.min_level_count]
                if not levels:
                    levels = [ordered[0][0]]
                columns = list(range(len(self.names), len(self.names) + len(levels)))
                self.set_stats[index] = {"levels": levels, "columns": columns}
                self.names.extend([f"{spec['name']}:{value}" for value in levels])
                self.used.append({"spec": spec, "used": True, "reason": f"{present} 行有非空集合"})
            else:
                self.used.append({"spec": spec, "used": False, "reason": "该建模任务不使用此特征类型"})
        self._fitted = True
        return self

    def transform(self, rows: Sequence[Sequence[Any]]) -> np.ndarray:
        if not self._fitted:
            raise RuntimeError("MatrixBuilder.transform called before fit")
        matrix = np.zeros((len(rows), len(self.names)), dtype=float)
        for index, spec in enumerate(self.specs):
            if index in self.numeric_stats:
                stats = self.numeric_stats[index]
                column = stats["columns"][0]
                for row_index, row in enumerate(rows):
                    value = finite_number(row[index])
                    if value is None:
                        value = stats["median"]
                    if self.scale:
                        value = (value - stats["mean"]) / stats["std"]
                    matrix[row_index, column] = value
            elif index in self.category_stats:
                stats = self.category_stats[index]
                mapping = {category: position for position, category in enumerate(stats["categories"])}
                other_position = mapping.get("__other__")
                for row_index, row in enumerate(rows):
                    value = row[index]
                    text = str(value).strip() if value is not None else ""
                    if not text:
                        text = stats["mode"]
                    position = mapping.get(text)
                    if position is None:
                        position = other_position
                    if position is not None:
                        matrix[row_index, stats["columns"][position]] = 1.0
            elif index in self.set_stats:
                stats = self.set_stats[index]
                mapping = {level: position for position, level in enumerate(stats["levels"])}
                for row_index, row in enumerate(rows):
                    value = row[index]
                    if value is None:
                        continue
                    items = [part.strip() for part in value.split("|")] if isinstance(value, str) else [str(part).strip() for part in value]
                    for item in items:
                        position = mapping.get(item)
                        if position is not None:
                            matrix[row_index, stats["columns"][position]] = 1.0
        return matrix


# ---------------------------------------------------------------------------
# FP-Growth
# ---------------------------------------------------------------------------


class _FPNode:
    __slots__ = ("item", "count", "parent", "children", "link")

    def __init__(self, item: str | None, count: int, parent: "_FPNode | None") -> None:
        self.item = item
        self.count = count
        self.parent = parent
        self.children: dict[str, _FPNode] = {}
        self.link: _FPNode | None = None


def _build_fp_tree(
    weighted_transactions: Sequence[tuple[Sequence[str], int]], min_count: int
) -> tuple[_FPNode | None, dict[str, list[Any]]]:
    counts: Counter[str] = Counter()
    for items, weight in weighted_transactions:
        for item in set(items):
            counts[item] += weight
    frequent = {item: count for item, count in counts.items() if count >= min_count}
    if not frequent:
        return None, {}
    order = {item: rank for rank, item in enumerate(sorted(frequent, key=lambda item: (-frequent[item], item)))}
    root = _FPNode(None, 0, None)
    header: dict[str, list[Any]] = {item: [frequent[item], None, None] for item in frequent}
    for items, weight in weighted_transactions:
        ordered = sorted({item for item in items if item in frequent}, key=lambda item: order[item])
        node = root
        for item in ordered:
            child = node.children.get(item)
            if child is None:
                child = _FPNode(item, 0, node)
                node.children[item] = child
                if header[item][1] is None:
                    header[item][1] = child
                else:
                    header[item][2].link = child
                header[item][2] = child
            child.count += weight
            node = child
    return root, header


def _mine_fp_tree(
    header: Mapping[str, list[Any]],
    min_count: int,
    prefix: tuple[str, ...],
    max_items: int,
    output: list[tuple[tuple[str, ...], int]],
    limit: int,
    state: dict[str, bool],
) -> None:
    for item in sorted(header, key=lambda name: (header[name][0], name)):
        if state["truncated"]:
            return
        support = int(header[item][0])
        new_prefix = prefix + (item,)
        if len(new_prefix) <= max_items:
            if len(output) >= limit:
                state["truncated"] = True
                return
            output.append((new_prefix, support))
        if len(new_prefix) >= max_items:
            continue
        patterns: list[tuple[list[str], int]] = []
        node = header[item][1]
        while node is not None:
            path: list[str] = []
            parent = node.parent
            while parent is not None and parent.item is not None:
                path.append(parent.item)
                parent = parent.parent
            if path:
                patterns.append((path, node.count))
            node = node.link
        if not patterns:
            continue
        cond_root, cond_header = _build_fp_tree(patterns, min_count)
        if cond_header:
            _mine_fp_tree(cond_header, min_count, new_prefix, max_items, output, limit, state)


def mine_frequent_itemsets(
    transactions: Sequence[Sequence[str]],
    min_count: int,
    *,
    max_items: int = 3,
    max_itemsets: int = 5000,
) -> tuple[list[dict[str, Any]], bool]:
    """Return frequent itemsets and whether the safety cap was hit.

    Each transaction is a set/list of item labels.  Support is counted on
    independent subjects, not on raw records.
    """
    weighted = [(list(dict.fromkeys(items)), 1) for items in transactions if items]
    output: list[tuple[tuple[str, ...], int]] = []
    state = {"truncated": False}
    root, header = _build_fp_tree(weighted, min_count)
    if header:
        _mine_fp_tree(header, min_count, (), max(1, max_items), output, max_itemsets, state)
    output.sort(key=lambda pair: (-pair[1], len(pair[0]), pair[0]))
    itemsets = [
        {"items": list(items), "support_count": int(support), "support_ratio": support / len(transactions) if transactions else 0.0}
        for items, support in output[:max_itemsets]
    ]
    return itemsets, bool(state["truncated"])


def support_count(transactions: Sequence[set[str]], items: Iterable[str]) -> int:
    wanted = set(items)
    return sum(1 for transaction in transactions if wanted <= transaction)


def derive_rules(
    itemsets: Sequence[Mapping[str, Any]],
    transactions: Sequence[Sequence[str]],
    *,
    min_confidence: float,
    min_lift: float,
    min_support_count: int,
    max_rules: int = 60,
) -> list[dict[str, Any]]:
    n = len(transactions)
    if not n:
        return []
    support_map = {frozenset(item["items"]): int(item["support_count"]) for item in itemsets}
    rules: list[dict[str, Any]] = []
    for itemset, count in support_map.items():
        if len(itemset) < 2 or count < min_support_count:
            continue
        ordered = sorted(itemset)
        for size in range(1, len(ordered)):
            for antecedent in combinations(ordered, size):
                consequent = tuple(item for item in ordered if item not in antecedent)
                antecedent_support = support_map.get(frozenset(antecedent))
                consequent_support = support_map.get(frozenset(consequent))
                if not antecedent_support or not consequent_support:
                    continue
                confidence = count / antecedent_support
                lift = confidence / (consequent_support / n)
                if confidence < min_confidence or lift < min_lift:
                    continue
                rules.append(
                    {
                        "antecedent": list(antecedent),
                        "consequent": list(consequent),
                        "support_count": int(count),
                        "support_ratio": count / n,
                        "confidence": float(confidence),
                        "lift": float(lift),
                        "consequent_ratio": consequent_support / n,
                    }
                )
    rules.sort(key=lambda rule: (-rule["lift"], -rule["confidence"], -rule["support_count"], rule["antecedent"]))
    return rules[:max_rules]


def rule_matches(transaction: set[str], antecedent: Sequence[str], consequent: Sequence[str]) -> bool:
    return set(antecedent) <= transaction and set(consequent) <= transaction


def evaluate_rule(
    rule: Mapping[str, Any], transactions: Sequence[Sequence[str]]
) -> dict[str, Any]:
    sets = [set(transaction) for transaction in transactions]
    n = len(sets)
    antecedent = set(rule["antecedent"])
    consequent = set(rule["consequent"])
    antecedent_count = sum(1 for transaction in sets if antecedent <= transaction)
    union_count = sum(1 for transaction in sets if antecedent <= transaction and consequent <= transaction)
    consequent_count = sum(1 for transaction in sets if consequent <= transaction)
    confidence = union_count / antecedent_count if antecedent_count else 0.0
    consequent_ratio = consequent_count / n if n else 0.0
    lift = confidence / consequent_ratio if consequent_ratio else 0.0
    return {
        "support_count": int(union_count),
        "support_ratio": union_count / n if n else 0.0,
        "confidence": float(confidence),
        "lift": float(lift),
        "antecedent_count": int(antecedent_count),
    }


# ---------------------------------------------------------------------------
# Gower distance and K-Medoids
# ---------------------------------------------------------------------------


def gower_matrix(
    specs: Sequence[Mapping[str, Any]],
    rows: Sequence[Sequence[Any]],
    weights: Mapping[str, float] | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Pairwise Gower distance with partial-distance renormalisation.

    Missing values never become a category and never make one enterprise look
    similar to another.  A dimension is skipped when either side is missing;
    the remaining weights are renormalised per pair.
    """
    n = len(rows)
    dimensions = len(specs)
    if n == 0 or dimensions == 0:
        return np.zeros((n, n), dtype=float), {"no_shared_pairs": 0}
    ranges: dict[int, float] = {}
    for index, spec in enumerate(specs):
        if spec["kind"] == "numeric":
            values = [finite_number(row[index]) for row in rows]
            values = [value for value in values if value is not None]
            if values:
                ranges[index] = max(values) - min(values)
    weight_vector = [float((weights or {}).get(spec["name"], spec.get("weight", 1.0))) for spec in specs]
    distance = np.zeros((n, n), dtype=float)
    no_shared = 0
    for left in range(n):
        for right in range(left + 1, n):
            numerator = 0.0
            denominator = 0.0
            for index, spec in enumerate(specs):
                weight = weight_vector[index]
                if weight <= 0:
                    continue
                first, second = rows[left][index], rows[right][index]
                if first is None or second is None:
                    continue
                kind = spec["kind"]
                if kind == "numeric":
                    first_value, second_value = finite_number(first), finite_number(second)
                    if first_value is None or second_value is None:
                        continue
                    spread = ranges.get(index, 0.0)
                    delta = 0.0 if spread <= 0 else abs(first_value - second_value) / spread
                elif kind == "categorical":
                    delta = 0.0 if str(first) == str(second) else 1.0
                elif kind == "set":
                    first_items = {str(part).strip() for part in first} if not isinstance(first, str) else {part.strip() for part in first.split("|") if part.strip()}
                    second_items = {str(part).strip() for part in second} if not isinstance(second, str) else {part.strip() for part in second.split("|") if part.strip()}
                    union = first_items | second_items
                    delta = 0.0 if not union else 1.0 - len(first_items & second_items) / len(union)
                else:
                    continue
                numerator += weight * delta
                denominator += weight
            if denominator <= 0:
                no_shared += 1
                value = 1.0
            else:
                value = numerator / denominator
            distance[left, right] = distance[right, left] = value
    return distance, {"no_shared_pairs": no_shared, "ranges": {specs[i]["name"]: ranges.get(i, 0.0) for i in range(dimensions) if specs[i]["kind"] == "numeric"}}


def _k_medoids_initialise(distance: np.ndarray, k: int, rng: np.random.Generator, random_start: bool) -> list[int]:
    n = distance.shape[0]
    if not random_start:
        first = int(np.argmin(distance.sum(axis=1)))
    else:
        first = int(rng.integers(0, n))
    medoids = [first]
    nearest = distance[first].copy()
    while len(medoids) < k:
        candidates = np.argsort(nearest, kind="stable")
        chosen = None
        for candidate in candidates[::-1]:
            if int(candidate) not in medoids:
                chosen = int(candidate)
                break
        if chosen is None:
            chosen = int(rng.integers(0, n))
        medoids.append(chosen)
        nearest = np.minimum(nearest, distance[chosen])
    return medoids


def k_medoids(
    distance: np.ndarray,
    k: int,
    *,
    seed: int = 20250601,
    n_init: int = 3,
    max_iter: int = 50,
) -> dict[str, Any]:
    """Deterministic PAM-style K-Medoids (Voronoi update)."""
    n = distance.shape[0]
    if not 1 <= k <= n:
        raise ValueError("k must lie between 1 and the number of subjects")
    rng = np.random.default_rng(seed)
    best: dict[str, Any] | None = None
    for attempt in range(max(1, n_init)):
        medoids = _k_medoids_initialise(distance, k, rng, random_start=attempt > 0)
        labels = np.zeros(n, dtype=int)
        for _ in range(max_iter):
            assignments = distance[:, medoids].argmin(axis=1)
            labels = assignments.astype(int)
            new_medoids: list[int] = []
            for cluster in range(k):
                members = np.where(labels == cluster)[0]
                if len(members) == 0:
                    nearest = distance[:, medoids].min(axis=1)
                    replacement = int(np.argmax(nearest))
                    new_medoids.append(replacement)
                else:
                    within = distance[np.ix_(members, members)]
                    new_medoids.append(int(members[int(np.argmin(within.sum(axis=1)))]))
            if new_medoids == medoids:
                break
            medoids = new_medoids
        assignments = distance[:, medoids].argmin(axis=1).astype(int)
        medoid_array = np.asarray(medoids, dtype=int)
        cost = float(distance[np.arange(n), medoid_array[assignments]].sum()) if n else 0.0
        candidate = {"labels": [int(value) for value in assignments], "medoids": medoids, "cost": cost}
        if best is None or cost < best["cost"]:
            best = candidate
    return best or {"labels": [], "medoids": [], "cost": None}


# ---------------------------------------------------------------------------
# Clustering: selection, stability and representatives
# ---------------------------------------------------------------------------


def cluster_sizes(labels: Sequence[int], ignore: int | None = None) -> list[int]:
    counts = Counter(int(label) for label in labels if label != ignore)
    return [counts[label] for label in sorted(counts)]


def choose_kmeans(
    matrix: np.ndarray,
    k_values: Sequence[int],
    *,
    seed: int,
    min_cluster_size: int,
) -> dict[str, Any]:
    best: dict[str, Any] | None = None
    attempts: list[dict[str, Any]] = []
    for k in k_values:
        if k < 2 or k >= len(matrix):
            continue
        model = KMeans(n_clusters=k, n_init=20, random_state=seed).fit(matrix)
        labels = model.labels_
        sizes = cluster_sizes(labels)
        if not sizes or min(sizes) < min_cluster_size:
            attempts.append({"k": k, "silhouette": None, "sizes": sizes, "skipped": "簇小于最小规模"})
            continue
        try:
            silhouette = float(silhouette_score(matrix, labels))
        except ValueError:
            silhouette = None
        attempts.append({"k": k, "silhouette": silhouette, "sizes": sizes})
        if silhouette is not None and (best is None or silhouette > best["silhouette"]):
            best = {
                "k": k,
                "silhouette": silhouette,
                "labels": [int(value) for value in labels],
                "inertia": float(model.inertia_),
            }
    return {"chosen": best, "attempts": attempts}


def choose_kmedoids(
    distance: np.ndarray,
    k_values: Sequence[int],
    *,
    seed: int,
    min_cluster_size: int,
) -> dict[str, Any]:
    best: dict[str, Any] | None = None
    attempts: list[dict[str, Any]] = []
    for k in k_values:
        if k < 2 or k >= len(distance):
            continue
        fitted = k_medoids(distance, k, seed=seed, n_init=3, max_iter=40)
        labels = fitted["labels"]
        sizes = cluster_sizes(labels)
        if not sizes or min(sizes) < min_cluster_size:
            attempts.append({"k": k, "silhouette": None, "sizes": sizes, "skipped": "簇小于最小规模"})
            continue
        try:
            silhouette = float(silhouette_score(distance, labels, metric="precomputed"))
        except ValueError:
            silhouette = None
        attempts.append({"k": k, "silhouette": silhouette, "sizes": sizes, "cost": fitted["cost"]})
        if silhouette is not None and (best is None or silhouette > best["silhouette"]):
            best = {
                "k": k,
                "silhouette": silhouette,
                "labels": labels,
                "medoids": fitted["medoids"],
                "cost": fitted["cost"],
            }
    return {"chosen": best, "attempts": attempts}


def bootstrap_stability(
    n: int,
    fit_predict: Callable[[np.ndarray], Sequence[int]],
    *,
    seed: int,
    rounds: int = 20,
    sample_ratio: float = 0.8,
) -> dict[str, Any]:
    if n < 6 or rounds < 2:
        return {"rounds": 0, "mean_ari": None, "min_ari": None, "note": "样本不足，未做重采样稳定性检验"}
    rng = np.random.default_rng(seed)
    size = max(3, min(n, int(round(n * max(0.5, min(0.95, sample_ratio))))))
    runs: list[dict[int, int]] = []
    for _ in range(rounds):
        indices = np.sort(rng.choice(n, size=size, replace=False))
        labels = list(fit_predict(indices))
        if len(labels) != len(indices):
            continue
        runs.append({int(index): int(label) for index, label in zip(indices, labels)})
    scores: list[float] = []
    for first, second in combinations(runs, 2):
        shared = sorted(set(first) & set(second))
        if len(shared) < max(6, n // 10):
            continue
        labels_first = [first[index] for index in shared]
        labels_second = [second[index] for index in shared]
        if len(set(labels_first)) < 2 or len(set(labels_second)) < 2:
            scores.append(0.0)
            continue
        scores.append(float(adjusted_rand_score(labels_first, labels_second)))
    return {
        "rounds": len(runs),
        "pairwise_comparisons": len(scores),
        "mean_ari": float(mean(scores)) if scores else None,
        "min_ari": float(min(scores)) if scores else None,
        "note": "两两重采样共享主体上的调整兰德指数",
    }


def cluster_jaccard(labels: Sequence[int], stable_runs: Sequence[Mapping[int, int]]) -> dict[int, float]:
    """Average best Jaccard match for every final cluster against resamples."""
    if not stable_runs:
        return {}
    final_members: dict[int, set[int]] = defaultdict(set)
    for index, label in enumerate(labels):
        if label >= 0:
            final_members[int(label)].add(index)
    scores: dict[int, list[float]] = defaultdict(list)
    for cluster, members in final_members.items():
        for run in stable_runs:
            run_members: dict[int, set[int]] = defaultdict(set)
            for index, label in run.items():
                if label >= 0:
                    run_members[int(label)].add(int(index))
            best = 0.0
            for candidate in run_members.values():
                union = members | candidate
                if union:
                    best = max(best, len(members & candidate) / len(union))
            scores[cluster].append(best)
    return {cluster: float(mean(values)) for cluster, values in scores.items()}


def fit_hdbscan(
    matrix: np.ndarray,
    *,
    min_cluster_size: int,
    min_samples: int,
) -> dict[str, Any]:
    model = HDBSCAN(
        min_cluster_size=max(2, int(min_cluster_size)),
        min_samples=max(1, int(min_samples)),
        cluster_selection_method="eom",
        allow_single_cluster=False,
        metric="euclidean",
    ).fit(matrix)
    labels = [int(value) for value in model.labels_]
    return {
        "labels": labels,
        "clusters": int(len({label for label in labels if label >= 0})),
        "noise": int(sum(1 for label in labels if label < 0)),
    }


def nearest_center(
    matrix: np.ndarray, labels: Sequence[int], clusters: Iterable[int] | None = None
) -> dict[int, list[int]]:
    """Return subject indices closest to each cluster centre, nearest first."""
    selected = sorted(set(labels) if clusters is None else set(clusters))
    result: dict[int, list[int]] = {}
    for cluster in selected:
        if cluster < 0:
            continue
        members = np.where(np.asarray(labels) == cluster)[0]
        if len(members) == 0:
            result[cluster] = []
            continue
        centre = matrix[members].mean(axis=0)
        distances = ((matrix[members] - centre) ** 2).sum(axis=1)
        order = members[np.argsort(distances, kind="stable")]
        result[cluster] = [int(index) for index in order]
    return result


def medoid_representatives(distance: np.ndarray, labels: Sequence[int], medoids: Sequence[int]) -> dict[int, list[int]]:
    result: dict[int, list[int]] = {}
    for cluster, medoid in enumerate(medoids):
        members = np.where(np.asarray(labels) == cluster)[0]
        if len(members) == 0:
            result[cluster] = []
            continue
        order = members[np.argsort(distance[medoid, members], kind="stable")]
        result[cluster] = [int(index) for index in order]
    return result


def rank_representatives(
    matrix: np.ndarray, labels: Sequence[int], representatives: Mapping[int, Sequence[int]], limit: int = 3
) -> dict[int, list[int]]:
    return {cluster: list(indices[:limit]) for cluster, indices in representatives.items()}


def feature_signature(
    specs: Sequence[Mapping[str, Any]],
    raw_rows: Sequence[Sequence[Any]],
    labels: Sequence[int],
    cluster: int,
) -> list[dict[str, Any]]:
    """Numeric/categorical differences between one cluster and all rows."""
    members = [index for index, label in enumerate(labels) if label == cluster]
    others = [index for index, label in enumerate(labels) if label != cluster]
    if not members or not others:
        return []
    result: list[dict[str, Any]] = []
    for index, spec in enumerate(specs):
        kind = spec["kind"]
        member_values = [raw_rows[i][index] for i in members if raw_rows[i][index] is not None]
        other_values = [raw_rows[i][index] for i in others if raw_rows[i][index] is not None]
        if kind == "numeric":
            member_numbers = [value for value in (finite_number(v) for v in member_values) if value is not None]
            other_numbers = [value for value in (finite_number(v) for v in other_values) if value is not None]
            if not member_numbers or not other_numbers:
                continue
            difference = mean(member_numbers) - mean(other_numbers)
            spread = standard_deviation(other_numbers)
            result.append(
                {
                    "feature": spec["name"],
                    "kind": "numeric",
                    "cluster_value": mean(member_numbers),
                    "other_value": mean(other_numbers),
                    "difference": difference,
                    "standardised_difference": difference / spread if spread else None,
                    "unit": spec.get("unit"),
                }
            )
        elif kind in ("categorical", "set"):
            member_counter: Counter[str] = Counter()
            other_counter: Counter[str] = Counter()
            member_total = max(1, len(members))
            other_total = max(1, len(others))
            for value in member_values:
                items = [value] if kind == "categorical" else (value if not isinstance(value, str) else value.split("|"))
                member_counter.update(str(item).strip() for item in items if str(item).strip())
            for value in other_values:
                items = [value] if kind == "categorical" else (value if not isinstance(value, str) else value.split("|"))
                other_counter.update(str(item).strip() for item in items if str(item).strip())
            for item, count in sorted(member_counter.items(), key=lambda kv: (-kv[1], str(kv[0])))[:3]:
                member_share = count / member_total
                other_share = other_counter.get(item, 0) / other_total
                if member_share - other_share < 0.05:
                    continue
                result.append(
                    {
                        "feature": spec["name"],
                        "kind": kind,
                        "value": item,
                        "cluster_share": member_share,
                        "other_share": other_share,
                        "difference": member_share - other_share,
                    }
                )
    result.sort(key=lambda item: (-abs(item.get("standardised_difference") or item.get("difference") or 0), item["feature"]))
    return result[:8]


# ---------------------------------------------------------------------------
# Supervised model constructors and cross-validation helpers
# ---------------------------------------------------------------------------


def make_model(kind: str, params: Mapping[str, Any], seed: int) -> Any:
    if kind == "logistic":
        from sklearn.linear_model import LogisticRegression

        return LogisticRegression(
            C=float(params.get("C", 1.0)),
            penalty="l2",
            solver="lbfgs",
            max_iter=3000,
            class_weight="balanced",
            random_state=seed,
        )
    if kind == "gradient_boosting":
        from sklearn.ensemble import HistGradientBoostingClassifier

        return HistGradientBoostingClassifier(
            learning_rate=float(params.get("learning_rate", 0.06)),
            max_iter=int(params.get("max_iter", 200)),
            max_leaf_nodes=int(params.get("max_leaf_nodes", 15)),
            min_samples_leaf=int(params.get("min_samples_leaf", 5)),
            l2_regularization=float(params.get("l2_regularization", 1.0)),
            early_stopping=False,
            class_weight="balanced",
            random_state=seed,
        )
    if kind == "ridge":
        from sklearn.linear_model import Ridge

        return Ridge(alpha=float(params.get("alpha", 1.0)), solver="auto")
    if kind == "random_forest":
        from sklearn.ensemble import RandomForestRegressor

        return RandomForestRegressor(
            n_estimators=int(params.get("n_estimators", 250)),
            max_depth=params.get("max_depth"),
            min_samples_leaf=int(params.get("min_samples_leaf", 3)),
            max_features=params.get("max_features", 0.5),
            random_state=seed,
            n_jobs=1,
        )
    raise ValueError(f"unknown model kind: {kind}")


def parameter_grid(kind: str, settings: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    settings = settings or {}
    if kind == "logistic":
        raw = settings.get("C_grid") or [0.03, 0.1, 0.3, 1.0, 3.0]
        return [{"C": float(value)} for value in raw]
    if kind == "ridge":
        raw = settings.get("alpha_grid") or [0.01, 0.1, 1.0, 10.0, 100.0]
        return [{"alpha": float(value)} for value in raw]
    if kind == "gradient_boosting":
        return [
            {
                "learning_rate": float(settings.get("learning_rate", 0.06)),
                "max_iter": int(settings.get("max_iter", 200)),
                "max_leaf_nodes": int(settings.get("max_leaf_nodes", 15)),
                "min_samples_leaf": int(settings.get("min_samples_leaf", 5)),
                "l2_regularization": float(settings.get("l2_regularization", 1.0)),
            }
        ]
    if kind == "random_forest":
        return [
            {
                "n_estimators": int(settings.get("n_estimators", 250)),
                "max_depth": settings.get("max_depth"),
                "min_samples_leaf": int(settings.get("min_samples_leaf", 3)),
                "max_features": settings.get("max_features", 0.5),
            }
        ]
    raise ValueError(f"unknown model kind: {kind}")


def cv_splits(
    n: int,
    y: Sequence[Any],
    *,
    task: str,
    groups: Sequence[str] | None,
    periods: Sequence[str] | None,
    seed: int,
    max_splits: int = 3,
) -> tuple[list[tuple[np.ndarray, np.ndarray]], str]:
    """Build deterministic CV folds from training rows only.

    Time folds never train on later periods; group folds never share a group
    between train and validation; otherwise a seeded stratified/random K-fold
    is used.
    """
    indices = np.arange(n)
    usable_periods = {str(period) for period in (periods or []) if str(period or "").strip()}
    if len(usable_periods) >= 2 and max_splits >= 2:
        ordered = sorted(usable_periods)
        unique = [str(period) for period in (periods or [])]
        folds: list[tuple[np.ndarray, np.ndarray]] = []
        # Expanding window: each later period becomes validation once.
        start = max(0, len(ordered) - max_splits)
        for position in range(start, len(ordered)):
            validation_period = ordered[position]
            validation = indices[[index for index, period in enumerate(unique) if period == validation_period]]
            train = indices[[index for index, period in enumerate(unique) if period in ordered[:position]]]
            if len(train) >= 4 and len(validation) >= 2:
                folds.append((train, validation))
        if len(folds) >= 2:
            return folds, "time_expanding"
    group_values = [str(group) for group in (groups or [])]
    usable_groups = {group for group in group_values if group}
    if len(usable_groups) >= 3 and max_splits >= 2:
        ordered_groups = sorted(usable_groups)
        rng = random.Random(seed)
        rng.shuffle(ordered_groups)
        folds = []
        for fold in range(min(max_splits, len(ordered_groups))):
            validation_groups = {
                group for position, group in enumerate(ordered_groups) if position % min(max_splits, len(ordered_groups)) == fold
            }
            validation = indices[[index for index, group in enumerate(group_values) if group in validation_groups]]
            train = indices[[index for index, group in enumerate(group_values) if group and group not in validation_groups]]
            if len(train) >= 4 and len(validation) >= 2:
                folds.append((train, validation))
        if len(folds) >= 2:
            return folds, "group"
    if task == "classify":
        from sklearn.model_selection import StratifiedKFold

        counts = Counter(str(value) for value in y)
        min_class = min(counts.values()) if counts else 0
        n_splits = max(2, min(max_splits, min_class))
        try:
            splitter = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=seed)
            folds = [(train, validation) for train, validation in splitter.split(indices, [str(value) for value in y])]
            if len(folds) >= 2:
                return folds, "stratified_random"
        except ValueError:
            pass
    from sklearn.model_selection import KFold

    n_splits = max(2, min(max_splits, n))
    if n_splits >= 2:
        splitter = KFold(n_splits=n_splits, shuffle=True, random_state=seed)
        return [(train, validation) for train, validation in splitter.split(indices)], "random"
    return [], "none"


def mean_fold_score(scores: Sequence[float]) -> dict[str, Any]:
    if not scores:
        return {"folds": 0, "mean": None, "std": None, "min": None, "max": None}
    return {
        "folds": len(scores),
        "mean": float(mean(scores)),
        "std": float(standard_deviation(scores)),
        "min": float(min(scores)),
        "max": float(max(scores)),
    }
