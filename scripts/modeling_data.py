"""Data assembly for cohort modeling.

The module keeps customer values local.  It reads only explicitly configured
row.local columns or files that the caller has already allowlisted; it never
reads environment files, credentials or arbitrary paths.  All subject-level
joins are one enterprise one row, and unknown targets stay unknown.
"""

from __future__ import annotations

import csv
import hashlib
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

MISSING_TOKENS = frozenset(
    {
        "",
        "-",
        "--",
        "—",
        "–",
        "null",
        "none",
        "nan",
        "n/a",
        "na",
        "暂无",
        "暂无数据",
        "无数据",
        "未查询",
        "未提供",
        "未返回",
        "未披露",
        "未知",
        "不详",
        "待核实",
        "无",
    }
)

_SUBJECT_ID_ALIASES = ("subject_id", "entity_id", "resolved_subject_id", "matched_subject_id")


class ModelingDataError(Exception):
    """Safe message for the report; never include file contents."""

    def __init__(self, reason: str, *, code: str = "invalid_data") -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = code


@dataclass
class Feature:
    name: str
    kind: str
    unit: str | None
    source: str
    values: dict[str, Any]
    as_of: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        present = sum(1 for value in self.values.values() if value is not None and value != "" and value != set())
        return {
            "name": self.name,
            "kind": self.kind,
            "unit": self.unit,
            "source": self.source,
            "valid_count": present,
            "missing_count": len(self.values) - present,
            "as_of": self.as_of,
        }


@dataclass
class Target:
    source: str
    kind: str
    definition: str
    unit: str | None
    values: dict[str, Any]
    periods: dict[str, str]
    known_at: dict[str, str] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)
    missing: dict[str, int] = field(default_factory=dict)
    status_reasons: dict[str, list[str]] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        known = sum(1 for value in self.values.values() if value is not None)
        return {
            "source": self.source,
            "kind": self.kind,
            "definition": self.definition,
            "unit": self.unit,
            "known_subjects": known,
            "missing_subjects": len(self.values) - known,
            "missing_reasons": dict(self.missing),
            "period_count": len(set(self.periods.values())),
            **self.meta,
        }


@dataclass
class Dataset:
    subjects: list[dict[str, Any]]
    features: list[Feature]
    target: Target | None
    sample: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    coverage: list[dict[str, Any]] = field(default_factory=list)
    report: dict[str, Any] = field(default_factory=dict)
    rows: list[dict[str, Any]] = field(default_factory=list)
    files: dict[str, dict[str, Any]] = field(default_factory=dict)

    def subject_index(self) -> dict[str, dict[str, Any]]:
        return {str(subject["subject_id"]): subject for subject in self.subjects}


# ---------------------------------------------------------------------------
# Generic parsing
# ---------------------------------------------------------------------------


def text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().casefold() in MISSING_TOKENS
    if isinstance(value, float) and math.isnan(value):
        return True
    return False


def normalise_key(value: Any) -> str:
    return re.sub(r"\s+", "", text(value)).upper()


def parse_number(value: Any, unit: str | None = None) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        raw = text(value).replace(",", "")
        if unit and raw.endswith(str(unit)):
            raw = raw[: -len(str(unit))].strip()
        if raw.endswith("%") and (unit or "").replace(" ", "") == "%":
            raw = raw[:-1].strip()
        try:
            number = float(raw)
        except ValueError:
            return None
    return number if math.isfinite(number) else None


_MONTH_RE = re.compile(r"^((?:19|20)\d{2})[-/年](\d{1,2})(?:月|$)")
_YEAR_RE = re.compile(r"^((?:19|20)\d{2})(?:年|年度|$)")
_DAY_RE = re.compile(r"^((?:19|20)\d{2})[-/年](\d{1,2})[-/月](\d{1,2})")


def parse_period(value: Any) -> tuple[str, str] | None:
    """Return ``(normalised period, start date ISO)`` without guessing a date."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and float(value).is_integer():
        year = int(value)
        if 1900 <= year <= 2100:
            return str(year), f"{year:04d}-01-01"
        return None
    raw = text(value)
    if not raw:
        return None
    day_match = _DAY_RE.match(raw)
    if day_match:
        year, month, day = (int(part) for part in day_match.groups())
        try:
            parsed = date(year, month, day)
        except ValueError:
            return None
        return parsed.isoformat(), parsed.isoformat()
    month_match = _MONTH_RE.match(raw)
    if month_match:
        year, month = int(month_match.group(1)), int(month_match.group(2))
        try:
            parsed = date(year, month, 1)
        except ValueError:
            return None
        return f"{year:04d}-{month:02d}", parsed.isoformat()
    year_match = _YEAR_RE.match(raw)
    if year_match:
        year = int(year_match.group(1))
        return str(year), f"{year:04d}-01-01"
    return None


def parse_timestamp(value: Any) -> datetime | None:
    raw = text(value)
    if not raw:
        return None
    raw = raw.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def month_bounds(month: str) -> tuple[date, date]:
    match = _MONTH_RE.match(text(month))
    if not match:
        raise ModelingDataError("MCP 目标月份必须是 YYYY-MM。")
    year, number = int(match.group(1)), int(match.group(2))
    start = date(year, number, 1)
    if number == 12:
        end = date(year + 1, 1, 1)
    else:
        end = date(year, number + 1, 1)
    return start, end


def _iso(value: Any) -> str | None:
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    return None


# ---------------------------------------------------------------------------
# Report and row indexes
# ---------------------------------------------------------------------------


def core_analysis(report: Mapping[str, Any]) -> dict[str, Any]:
    core = report.get("core_analysis") or report.get("coreAnalysis") or {}
    return core if isinstance(core, Mapping) else {}


def as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def subject_id_of(record: Mapping[str, Any]) -> str:
    for key in _SUBJECT_ID_ALIASES:
        value = record.get(key)
        if value is not None and text(value):
            return text(value)
    return ""


def collect_report_rows(report: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    core = core_analysis(report)
    profiles = [dict(item) for item in as_list(core.get("profiles")) if isinstance(item, Mapping)]
    mappings = [dict(item) for item in as_list(core.get("mappings")) if isinstance(item, Mapping)]
    evidence = []
    for container in (core.get("evidence"), report.get("evidence")):
        evidence.extend(dict(item) for item in as_list(container) if isinstance(item, Mapping))
    coverage = []
    for container in (core.get("coverage"), report.get("coverage")):
        coverage.extend(dict(item) for item in as_list(container) if isinstance(item, Mapping))
    return profiles, mappings, evidence + coverage


# ---------------------------------------------------------------------------
# File loading (explicit CSV/XLSX only)
# ---------------------------------------------------------------------------


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def _read_csv(path: Path, spec: Mapping[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    encoding = text(spec.get("encoding")) or "utf-8-sig"
    delimiter = spec.get("delimiter")
    try:
        with path.open("r", encoding=encoding, newline="") as stream:
            sample = stream.read(8192)
            stream.seek(0)
            if not delimiter:
                try:
                    delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
                except csv.Error:
                    delimiter = ","
            reader = csv.reader(stream, delimiter=str(delimiter))
            all_rows = list(reader)
    except (OSError, UnicodeError, csv.Error):
        raise ModelingDataError(f"不能读取本地 CSV 文件 {path.name}；请检查授权、路径与编码。") from None
    return _table_from_matrix(all_rows, spec)


def _read_xlsx(path: Path, spec: Mapping[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise ModelingDataError("缺少 openpyxl，无法读取本地 XLSX；请改用 CSV 或安装 openpyxl。") from None
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except (OSError, ValueError):
        raise ModelingDataError(f"不能读取本地 XLSX 文件 {path.name}；请检查授权、路径与工作表。") from None
    try:
        sheet_name = spec.get("sheet")
        if sheet_name:
            if sheet_name not in workbook.sheetnames:
                raise ModelingDataError(f"本地 XLSX 不存在工作表 {sheet_name}。")
            sheet = workbook[sheet_name]
        else:
            sheet = workbook[workbook.sheetnames[0]]
        matrix: list[list[Any]] = []
        for row in sheet.iter_rows(values_only=True):
            matrix.append([_iso(value) if isinstance(value, (datetime, date)) else value for value in row])
            if len(matrix) > 200_000:
                raise ModelingDataError("本地 XLSX 行数超过 200000，拒绝在内存中展开。")
    finally:
        workbook.close()
    return _table_from_matrix(matrix, spec)


def _table_from_matrix(matrix: Sequence[Sequence[Any]], spec: Mapping[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    header_row = max(1, int(spec.get("header_row", 1)))
    if len(matrix) < header_row:
        raise ModelingDataError("本地数据表没有表头行。")
    header = [text(value) if value is not None else "" for value in matrix[header_row - 1]]
    columns: list[str] = []
    seen: Counter[str] = Counter()
    for position, name in enumerate(header):
        if not name:
            continue
        seen[name] += 1
        columns.append(name if seen[name] == 1 else f"{name}__{seen[name]}")
    indexes = [position for position, name in enumerate(header) if name]
    rows: list[dict[str, Any]] = []
    for raw in matrix[header_row:]:
        record = {}
        for position, name in zip(indexes, columns):
            record[name] = raw[position] if position < len(raw) else None
        if any(not is_missing(value) for value in record.values()):
            rows.append(record)
    return columns, rows


def load_file(spec: Mapping[str, Any], *, base_dir: Path | None = None) -> dict[str, Any]:
    raw_path = spec.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ModelingDataError("本地文件配置缺少 path。")
    path = Path(raw_path).expanduser()
    if not path.is_absolute() and base_dir is not None:
        path = base_dir / path
    if path.name.casefold() == ".env" or any(part.casefold() == ".env" for part in path.parts):
        raise ModelingDataError("拒绝读取 .env 或凭证文件。")
    if not path.is_file():
        raise ModelingDataError(f"本地文件不存在或不是普通文件：{path.name}。")
    suffix = path.suffix.casefold()
    declared = text(spec.get("format")).casefold()
    if declared and declared != "auto" and f".{declared}" not in (suffix, ".xlsx" if suffix == ".xlsm" else suffix):
        raise ModelingDataError("文件扩展名与声明的 format 不一致。")
    if suffix not in (".csv", ".xlsx", ".xlsm"):
        raise ModelingDataError("只支持显式授权的 CSV/XLSX 本地列与目标。")
    if suffix == ".csv":
        columns, rows = _read_csv(path, spec)
    else:
        columns, rows = _read_xlsx(path, spec)
    return {
        "path": str(path),
        "name": path.name,
        "digest": _file_digest(path),
        "columns": columns,
        "rows": rows,
        "sheet": spec.get("sheet"),
        "key": dict(spec.get("key") or {}),
    }


def resolve_file(spec: Mapping[str, Any], files: Mapping[str, dict[str, Any]]) -> dict[str, Any] | None:
    reference = spec.get("file") or spec.get("file_id")
    if isinstance(reference, str):
        if reference not in files:
            raise ModelingDataError(f"未找到已配置的本地文件 {reference}。")
        return files[reference]
    if isinstance(spec.get("path"), str):
        return load_file(spec)
    return None


# ---------------------------------------------------------------------------
# Subject table
# ---------------------------------------------------------------------------


def _representative_rows(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return sorted(
        rows,
        key=lambda row: (
            int(row.get("source_row_number") or 0),
            str(row.get("row_id") or ""),
        ),
    )


def _row_identity(row: Mapping[str, Any]) -> str:
    code = normalise_key(row.get("social_credit_code"))
    if code:
        return f"code:{code}"
    name = text(row.get("enterprise_name"))
    if name:
        return f"name:{name}"
    return f"row:{text(row.get('row_id'))}"


def build_subject_table(report: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    profiles, mappings, _ = collect_report_rows(report)
    profile_by_id = {}
    for profile in profiles:
        subject_id = subject_id_of(profile)
        if subject_id:
            profile_by_id[subject_id] = profile
    mapping_by_row: dict[str, str] = {}
    for mapping in mappings:
        row_id = text(mapping.get("row_id"))
        subject_id = subject_id_of(mapping)
        if row_id and subject_id:
            mapping_by_row[row_id] = subject_id
    has_mapping = bool(mapping_by_row)
    row_by_subject: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unconfirmed: list[str] = []
    for source in rows:
        row = dict(source) if isinstance(source, Mapping) else {}
        row_id = text(row.get("row_id"))
        subject_id = mapping_by_row.get(row_id) if has_mapping else ""
        if not subject_id:
            if has_mapping:
                unconfirmed.append(row_id)
                continue
            subject_id = _row_identity(row)
        row_by_subject[subject_id].append(row)
    subjects: list[dict[str, Any]] = []
    for subject_id in sorted(row_by_subject, key=lambda key: _representative_rows(row_by_subject[key])[0].get("source_row_number") or 0):
        subject_rows = _representative_rows(row_by_subject[subject_id])
        first = subject_rows[0]
        profile = profile_by_id.get(subject_id, {})
        subjects.append(
            {
                "subject_id": subject_id,
                "enterprise_name": text(first.get("enterprise_name")) or text(profile.get("enterprise_name")),
                "social_credit_code": text(first.get("social_credit_code") or profile.get("social_credit_code")),
                "profile": profile,
                "rows": subject_rows,
                "local": dict(first.get("local") or {}) if isinstance(first.get("local"), Mapping) else {},
                "source_row_numbers": [int(row.get("source_row_number") or 0) for row in subject_rows],
                "duplicate_row_count": len(subject_rows),
            }
        )
    known_ids = {subject["subject_id"] for subject in subjects}
    for subject_id, profile in profile_by_id.items():
        if subject_id in known_ids:
            continue
        subjects.append(
            {
                "subject_id": subject_id,
                "enterprise_name": text(profile.get("enterprise_name")),
                "social_credit_code": text(profile.get("social_credit_code")),
                "profile": profile,
                "rows": [],
                "local": {},
                "source_row_numbers": [],
                "duplicate_row_count": 0,
            }
        )
    subjects.sort(key=lambda subject: (subject["source_row_numbers"][0] if subject["source_row_numbers"] else 10**9, subject["subject_id"]))
    if has_mapping and unconfirmed:
        warnings.append(f"{len(unconfirmed)} 个输入行未确权成功，未进入建模样本。")
    if not has_mapping and rows:
        warnings.append("报告没有确权映射，按信用代码/名称/行号去重；名称相同不等于同一主体，结果仅作本地探索。")
    if not subjects:
        raise ModelingDataError("没有可用于建模的已确权独立主体。", code="no_subjects")
    info = {
        "input_rows": len(rows),
        "unique_subjects": len(subjects),
        "confirmed_subjects": len(subjects),
        "unconfirmed_rows": len(unconfirmed),
        "duplicate_rows_collapsed": max(0, len(rows) - len(unconfirmed) - len(subjects)) if has_mapping else max(0, len(rows) - len(subjects)),
    }
    return info, subjects, warnings


def _local_values(subject: Mapping[str, Any], column: str) -> tuple[Any, int]:
    values: list[Any] = []
    for row in subject.get("rows") or []:
        local = row.get("local") if isinstance(row.get("local"), Mapping) else {}
        if column in local:
            values.append(local.get(column))
    if not values:
        return None, 0
    first = values[0]
    conflicts = sum(1 for value in values[1:] if text(value) != text(first))
    return first, conflicts


# ---------------------------------------------------------------------------
# Feature extraction
# ---------------------------------------------------------------------------


def _feature_kind(spec: Mapping[str, Any], values: Sequence[Any]) -> str:
    declared = text(spec.get("type") or spec.get("kind")).casefold()
    if declared in ("numeric", "number", "numeric_value"):
        return "numeric"
    if declared in ("categorical", "category", "string"):
        return "categorical"
    if declared in ("set", "multi", "multi_value", "tags"):
        return "set"
    observed = [value for value in values if not is_missing(value)]
    if not observed:
        return "categorical"
    numbers = [parse_number(value, spec.get("unit")) for value in observed]
    return "numeric" if sum(number is not None for number in numbers) >= max(1, int(0.8 * len(numbers))) else "categorical"


def _normalise_feature_value(kind: str, value: Any, spec: Mapping[str, Any]) -> Any:
    if is_missing(value):
        return None
    if kind == "numeric":
        return parse_number(value, spec.get("unit"))
    if kind == "set":
        if isinstance(value, str):
            delimiters = spec.get("delimiters") or [",", "，", ";", "；", "、", "|"]
            parts = [value]
            for delimiter in delimiters:
                parts = [piece for part in parts for piece in str(part).split(delimiter)]
            return frozenset(piece.strip() for piece in parts if piece.strip())
        if isinstance(value, (list, tuple, set)):
            return frozenset(text(part) for part in value if text(part))
        return frozenset({text(value)}) if text(value) else None
    return text(value)


def feature_from_local_column(
    spec: Mapping[str, Any],
    subjects: Sequence[Mapping[str, Any]],
    *,
    files: Mapping[str, dict[str, Any]],
) -> Feature:
    name = text(spec.get("name") or spec.get("column"))
    column = text(spec.get("column") or name)
    if not name:
        raise ModelingDataError("本地特征缺少 name/column。")
    table = resolve_file(spec, files) if (spec.get("file") or spec.get("file_id") or spec.get("path")) else None
    values: dict[str, Any] = {}
    conflicts = 0
    missing = 0
    if table is not None:
        records = _index_file(table)
        key_spec = dict(table.get("key") or {})
        for subject in subjects:
            key = _subject_file_key(subject, key_spec)
            record = records.get(key) if key else None
            raw = record.get(column) if record else None
            values[str(subject["subject_id"])] = raw
            if is_missing(raw):
                missing += 1
    else:
        for subject in subjects:
            raw, conflict = _local_values(subject, column)
            conflicts += conflict
            values[str(subject["subject_id"])] = raw
            if is_missing(raw):
                missing += 1
    kind = _feature_kind(spec, list(values.values()))
    normalised = {
        subject_id: _normalise_feature_value(kind, raw, spec) for subject_id, raw in values.items()
    }
    source = (
        f"file:{table['name']}#{table['digest']}"
        if table is not None
        else ("row.local" if not spec.get("file") else "local")
    )
    meta: dict[str, Any] = {
        "column": column,
        "missing_count": missing,
        "duplicate_conflicts": conflicts,
    }
    if table is not None:
        meta.update({"file": table["name"], "file_digest": table["digest"], "sheet": table.get("sheet")})
    return Feature(
        name=name,
        kind=kind,
        unit=text(spec.get("unit")) or None,
        source=source,
        values=normalised,
        as_of=text(spec.get("as_of")) or None,
        meta=meta,
    )


def _profile_value(profile: Mapping[str, Any], field_name: str) -> Any:
    aliases = {
        "industry": ("industry", "industry_name", "行业"),
        "size": ("size", "scale", "enterprise_size", "规模"),
        "province": ("province", "province_name", "注册省"),
        "city": ("city", "city_name", "注册市"),
        "keywords": ("keywords", "business_keywords", "tags", "业务关键词"),
        "main_business": ("main_business", "main_products", "business", "主营业务", "主营产品", "主营"),
        "group_id": ("group_id", "organization_id"),
    }
    for key in aliases.get(field_name, (field_name,)):
        if key in profile and not is_missing(profile.get(key)):
            return profile.get(key)
    return None


def feature_from_profile(
    spec: Mapping[str, Any], subjects: Sequence[Mapping[str, Any]]
) -> Feature:
    name = text(spec.get("name") or spec.get("field"))
    field_name = text(spec.get("field") or name)
    if not name or not field_name:
        raise ModelingDataError("画像特征缺少 name/field。")
    declared = text(spec.get("type") or spec.get("kind")).casefold()
    if field_name == "keywords":
        kind = "set"
    elif declared in ("numeric", "number"):
        kind = "numeric"
    elif declared in ("set", "multi", "tags"):
        kind = "set"
    else:
        kind = "categorical"
    values: dict[str, Any] = {}
    for subject in subjects:
        raw = _profile_value(subject.get("profile") or {}, field_name)
        values[str(subject["subject_id"])] = _normalise_feature_value(kind, raw, spec)
    return Feature(
        name=name,
        kind=kind,
        unit=text(spec.get("unit")) or None,
        source="report.profile",
        values=values,
        as_of=text(spec.get("as_of")) or None,
        meta={"field": field_name},
    )


def _get_path(value: Any, path: str) -> Any:
    current = value
    for part in str(path).split("."):
        if not part:
            continue
        if isinstance(current, Mapping):
            current = current.get(part)
        elif isinstance(current, (list, tuple)) and part.isdigit():
            position = int(part)
            current = current[position] if 0 <= position < len(current) else None
        else:
            return None
        if current is None:
            return None
    return current


def feature_from_topics(
    spec: Mapping[str, Any], subjects: Sequence[Mapping[str, Any]], topics: Sequence[Mapping[str, Any]]
) -> Feature:
    name = text(spec.get("name"))
    field_name = text(spec.get("field"))
    if not name or not field_name:
        raise ModelingDataError("MCP 专题特征缺少 name/field。")
    wanted_topic = text(spec.get("topic"))
    aggregate = text(spec.get("aggregate") or "first").casefold()
    index: dict[str, list[Any]] = defaultdict(list)
    for record in topics:
        if not isinstance(record, Mapping):
            continue
        if wanted_topic and text(record.get("topic") or record.get("routing_key")) != wanted_topic:
            continue
        subject_id = subject_id_of(record)
        if not subject_id:
            continue
        value = _get_path(record, field_name)
        if not is_missing(value):
            index[subject_id].append(value)
    kind = text(spec.get("type") or spec.get("kind")).casefold() or "numeric"
    if kind not in ("numeric", "categorical", "set"):
        kind = "numeric"
    values: dict[str, Any] = {}
    for subject in subjects:
        subject_id = str(subject["subject_id"])
        candidates = index.get(subject_id, [])
        raw: Any = None
        if candidates:
            if aggregate == "sum":
                numbers = [parse_number(value, spec.get("unit")) for value in candidates]
                numbers = [number for number in numbers if number is not None]
                raw = sum(numbers) if numbers else None
            elif aggregate == "mean":
                numbers = [parse_number(value, spec.get("unit")) for value in candidates]
                numbers = [number for number in numbers if number is not None]
                raw = sum(numbers) / len(numbers) if numbers else None
            elif aggregate == "max":
                numbers = [parse_number(value, spec.get("unit")) for value in candidates]
                numbers = [number for number in numbers if number is not None]
                raw = max(numbers) if numbers else None
            elif aggregate == "min":
                numbers = [parse_number(value, spec.get("unit")) for value in candidates]
                numbers = [number for number in numbers if number is not None]
                raw = min(numbers) if numbers else None
            else:
                raw = candidates[0]
        values[subject_id] = _normalise_feature_value(kind, raw, spec)
    return Feature(
        name=name,
        kind=kind,
        unit=text(spec.get("unit")) or None,
        source=f"report.topics:{wanted_topic or 'any'}",
        values=values,
        as_of=text(spec.get("as_of")) or None,
        meta={"field": field_name, "topic": wanted_topic or None, "aggregate": aggregate},
    )


def _index_file(table: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    key_spec = dict(table.get("key") or {})
    key_column = text(key_spec.get("column")) or "row_id"
    index: dict[str, dict[str, Any]] = {}
    duplicates: set[str] = set()
    for record in table.get("rows") or []:
        raw = record.get(key_column)
        key = normalise_key(raw) if key_spec.get("kind") in ("social_credit_code", "enterprise_name") else text(raw)
        if not key:
            continue
        if key in index:
            duplicates.add(key)
        else:
            index[key] = record
    if duplicates:
        # Ambiguous file keys must not be resolved arbitrarily.
        for key in duplicates:
            index.pop(key, None)
    table["duplicate_keys"] = len(duplicates)
    return index


def _subject_file_key(subject: Mapping[str, Any], key_spec: Mapping[str, Any]) -> str:
    kind = text(key_spec.get("kind") or "row_id")
    column = text(key_spec.get("column"))
    if kind == "subject_id":
        return text(subject.get("subject_id"))
    if kind == "row_id":
        row_id = text(key_spec.get("row_id") or (subject.get("rows") or [{}])[0].get("row_id"))
        return row_id
    if kind == "local_column":
        value, _ = _local_values(subject, column)
        return text(value)
    if kind == "social_credit_code":
        return normalise_key(subject.get("social_credit_code"))
    if kind == "enterprise_name":
        return normalise_key(subject.get("enterprise_name"))
    return ""


def _evidence_time_matches(record: Mapping[str, Any], wanted: Any) -> bool:
    if wanted is None:
        return True
    business_time = record.get("business_time") if isinstance(record.get("business_time"), Mapping) else {}
    actual = text(business_time.get("value"))
    if isinstance(wanted, str):
        return actual == wanted
    if isinstance(wanted, Mapping):
        if "month" in wanted and actual != text(wanted["month"]):
            return False
        if "year" in wanted and actual != text(wanted["year"]):
            return False
        if "before" in wanted and actual >= text(wanted["before"]):
            return False
        if "after" in wanted and actual <= text(wanted["after"]):
            return False
        if "in" in wanted and actual not in {text(value) for value in as_list(wanted["in"])}:
            return False
    return True


def _evidence_matches(record: Mapping[str, Any], spec: Mapping[str, Any]) -> bool:
    if spec.get("product_id") and text(record.get("product_id")) != text(spec["product_id"]):
        return False
    if spec.get("topic") and text(record.get("topic")) != text(spec["topic"]):
        return False
    if spec.get("source_field") and text(record.get("source_field")) != text(spec["source_field"]):
        return False
    statuses = spec.get("statuses") or ["observed", "zero"]
    if text(record.get("status")) not in {text(status) for status in statuses}:
        return False
    if "business_time" in spec and not _evidence_time_matches(record, spec.get("business_time")):
        return False
    return True


def feature_from_evidence(
    spec: Mapping[str, Any], subjects: Sequence[Mapping[str, Any]], evidence: Sequence[Mapping[str, Any]]
) -> Feature:
    name = text(spec.get("name"))
    if not name:
        raise ModelingDataError("MCP 证据特征缺少 name。")
    aggregation = text(spec.get("aggregation") or "count").casefold()
    as_of = text(spec.get("as_of")) or None
    as_of_dt = parse_timestamp(as_of) if as_of else None
    matching = [record for record in evidence if isinstance(record, Mapping) and _evidence_matches(record, spec)]
    late_excluded = 0
    if as_of_dt is not None:
        filtered = []
        for record in matching:
            acquired = parse_timestamp(record.get("acquired_at"))
            if acquired is None or acquired > as_of_dt:
                late_excluded += 1
                continue
            filtered.append(record)
        matching = filtered
    by_subject: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for record in matching:
        subject_id = subject_id_of(record)
        if subject_id:
            by_subject[subject_id].append(record)
    kind = "numeric"
    if aggregation in ("set", "distinct_values"):
        kind = "set"
    values: dict[str, Any] = {}
    for subject in subjects:
        subject_id = str(subject["subject_id"])
        records = by_subject.get(subject_id, [])
        raw: Any = None
        if aggregation in ("count", "count_records"):
            if records:
                raw = len({text(record.get("source_record_id")) for record in records}) if aggregation == "count_records" else len(records)
            elif spec.get("empty_means_zero"):
                raw = 0
        elif aggregation in ("sum", "mean", "max", "min"):
            numbers = []
            for record in records:
                number = parse_number(record.get("numeric_value"))
                if number is not None:
                    numbers.append(number)
            if numbers:
                if aggregation == "sum":
                    raw = sum(numbers)
                elif aggregation == "mean":
                    raw = sum(numbers) / len(numbers)
                elif aggregation == "max":
                    raw = max(numbers)
                else:
                    raw = min(numbers)
            elif spec.get("empty_means_zero") and records:
                raw = 0
        elif aggregation in ("set", "distinct_values"):
            values_set = {text(record.get("display_value")) for record in records if text(record.get("display_value"))}
            raw = values_set or None
        elif aggregation == "latest":
            candidates = sorted(records, key=lambda record: text(record.get("business_time", {}).get("value") if isinstance(record.get("business_time"), Mapping) else ""))
            if candidates:
                raw = parse_number(candidates[-1].get("numeric_value"))
        values[subject_id] = _normalise_feature_value(kind, raw, spec)
    return Feature(
        name=name,
        kind=kind,
        unit=text(spec.get("unit")) or None,
        source=f"report.evidence:{text(spec.get('product_id'))}",
        values=values,
        as_of=as_of,
        meta={
            "aggregation": aggregation,
            "matching_records": len(matching),
            "late_records_excluded": late_excluded,
            "product_id": text(spec.get("product_id")),
            "source_field": text(spec.get("source_field")),
            "business_time": spec.get("business_time"),
        },
    )


# ---------------------------------------------------------------------------
# Targets
# ---------------------------------------------------------------------------


def _target_time_value(
    subject: Mapping[str, Any],
    time_spec: Mapping[str, Any],
    file_record: Mapping[str, Any] | None = None,
) -> Any:
    kind = text(time_spec.get("kind") or "column").casefold()
    if kind == "fixed":
        return time_spec.get("value")
    column = text(time_spec.get("column"))
    if not column:
        return None
    if file_record is not None and column in file_record:
        return file_record.get(column)
    if column in (subject.get("local") or {}):
        return (subject.get("local") or {}).get(column)
    if column == "period":
        return subject.get("period")
    return None


def _subject_records_for_file(
    subjects: Sequence[Mapping[str, Any]], table: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    records = _index_file(table)
    key_spec = dict(table.get("key") or {})
    result: dict[str, dict[str, Any]] = {}
    for subject in subjects:
        key = _subject_file_key(subject, key_spec)
        if key and key in records:
            result[str(subject["subject_id"])] = records[key]
    return result


def build_local_target(
    spec: Mapping[str, Any],
    subjects: Sequence[Mapping[str, Any]],
    *,
    files: Mapping[str, dict[str, Any]],
) -> Target:
    source = text(spec.get("source"))
    definition = text(spec.get("definition"))
    unit = text(spec.get("unit")) or None
    kind = text(spec.get("kind") or "numeric").casefold()
    if kind not in ("numeric", "categorical"):
        raise ModelingDataError("本地目标 kind 只能是 numeric 或 categorical。")
    if not definition:
        raise ModelingDataError("本地目标必须写清独立业务定义（target.definition）。", code="target_definition_missing")
    if not unit:
        raise ModelingDataError("本地目标必须写明单位（target.unit）；类别目标可写“类别”。", code="target_unit_missing")
    time_spec = spec.get("time")
    if not isinstance(time_spec, Mapping) or not text(time_spec.get("kind") or "column") in ("column", "fixed"):
        raise ModelingDataError("本地历史目标必须提供结果时间定义（target.time）。", code="target_time_missing")
    column = text(spec.get("column"))
    if not column:
        raise ModelingDataError("本地目标缺少 column。")
    table = None
    record_by_subject: dict[str, dict[str, Any]] = {}
    if source == "file_column":
        table = resolve_file(spec, files)
        if table is None:
            raise ModelingDataError("本地文件目标没有可解析的 file 配置。")
        record_by_subject = _subject_records_for_file(subjects, table)
    values: dict[str, Any] = {}
    periods: dict[str, str] = {}
    known_at: dict[str, str] = {}
    missing: Counter[str] = Counter()
    reasons: dict[str, list[str]] = defaultdict(list)
    for subject in subjects:
        subject_id = str(subject["subject_id"])
        record = record_by_subject.get(subject_id)
        conflicts = 0
        if source == "file_column":
            raw = record.get(column) if record else None
        else:
            raw, conflicts = _local_values(subject, column)
        if conflicts:
            values[subject_id] = None
            missing["target_conflict"] += 1
            reasons["target_conflict"].append(subject_id)
            continue
        if is_missing(raw):
            values[subject_id] = None
            missing["target_missing"] += 1
            reasons["target_missing"].append(subject_id)
            continue
        if kind == "numeric":
            parsed = parse_number(raw, unit)
            if parsed is None:
                values[subject_id] = None
                missing["target_non_numeric"] += 1
                reasons["target_non_numeric"].append(subject_id)
                continue
            allowed = spec.get("valid_range")
            if isinstance(allowed, (list, tuple)) and len(allowed) == 2:
                try:
                    low, high = parse_number(allowed[0]), parse_number(allowed[1])
                except (TypeError, ValueError):
                    low, high = None, None
                if low is not None and high is not None and not (low <= parsed <= high):
                    values[subject_id] = None
                    missing["target_out_of_range"] += 1
                    reasons["target_out_of_range"].append(subject_id)
                    continue
            values[subject_id] = parsed
        else:
            values[subject_id] = text(raw)
        time_value = _target_time_value(subject, time_spec, record)
        parsed_period = parse_period(time_value)
        if parsed_period is None:
            if values[subject_id] is not None:
                missing["target_period_missing"] += 1
                reasons["target_period_missing"].append(subject_id)
            values[subject_id] = None
            continue
        periods[subject_id] = parsed_period[0]
        known_spec = spec.get("known_at")
        if isinstance(known_spec, Mapping) and text(known_spec.get("column")):
            if record is not None and text(known_spec["column"]) in record:
                known = record.get(text(known_spec["column"]))
            else:
                known, _ = _local_values(subject, text(known_spec["column"]))
            parsed_known = parse_timestamp(known)
            if parsed_known:
                known_at[subject_id] = parsed_known.isoformat()
    target = Target(
        source=source,
        kind=kind,
        definition=definition,
        unit=unit,
        values=values,
        periods=periods,
        known_at=known_at,
        meta={
            "time": dict(time_spec),
            "column": column,
            "file": table["name"] if table else None,
            "file_digest": table["digest"] if table else None,
            "authorized": bool(spec.get("authorized")),
        },
        missing=dict(missing),
        status_reasons={key: value[:50] for key, value in reasons.items()},
    )
    return target


# ---------------------------------------------------------------------------
# MCP comparable-store monthly target
# ---------------------------------------------------------------------------


def _evidence_records(
    evidence: Sequence[Mapping[str, Any]],
    *,
    product_id: str,
    wanted_month: str | None = None,
    as_of: datetime | None = None,
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, int]]:
    """Group evidence into source records by ``(source_record_id, month)``."""
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    stats = Counter()
    for record in evidence:
        if not isinstance(record, Mapping) or text(record.get("product_id")) != product_id:
            continue
        business_time = record.get("business_time") if isinstance(record.get("business_time"), Mapping) else {}
        month = text(business_time.get("value"))
        if wanted_month is not None and month != wanted_month:
            continue
        acquired = parse_timestamp(record.get("acquired_at"))
        if as_of is not None and (acquired is None or acquired > as_of):
            stats["late_records_excluded"] += 1
            continue
        source_id = text(record.get("source_record_id"))
        if not source_id:
            continue
        key = (source_id, month)
        bucket = grouped.setdefault(key, {"fields": {}, "acquired": [], "flags": set(), "month": month})
        field_name = text(record.get("source_field"))
        if field_name:
            bucket["fields"][field_name] = record
        if acquired is not None:
            bucket["acquired"].append(acquired)
        for flag in as_list(record.get("quality_flags")):
            bucket["flags"].add(text(flag))
    for bucket in grouped.values():
        bucket["acquired_at"] = min(bucket["acquired"]) if bucket["acquired"] else None
    return grouped, dict(stats)


def _field(record: Mapping[str, Any], name: str) -> Any:
    bucket = record.get("fields") or {}
    direct = bucket.get(name)
    if direct:
        return direct.get("display_value") if direct.get("display_value") is not None else direct.get("raw_value")
    for key, evidence in bucket.items():
        if key.rsplit(".", 1)[-1] == name:
            return evidence.get("display_value") if evidence.get("display_value") is not None else evidence.get("raw_value")
    return None


def _field_number(record: Mapping[str, Any], name: str) -> float | None:
    bucket = record.get("fields") or {}
    direct = bucket.get(name)
    if direct:
        return parse_number(direct.get("numeric_value"))
    for key, evidence in bucket.items():
        if key.rsplit(".", 1)[-1] == name:
            return parse_number(evidence.get("numeric_value"))
    return None


def _field_unit(record: Mapping[str, Any], name: str) -> str:
    bucket = record.get("fields") or {}
    direct = bucket.get(name)
    if direct:
        return text(direct.get("unit"))
    for key, evidence in bucket.items():
        if key.rsplit(".", 1)[-1] == name:
            return text(evidence.get("unit"))
    return ""


def _field_status(record: Mapping[str, Any], name: str) -> str:
    bucket = record.get("fields") or {}
    direct = bucket.get(name)
    if direct:
        return text(direct.get("status"))
    for key, evidence in bucket.items():
        if key.rsplit(".", 1)[-1] == name:
            return text(evidence.get("status"))
    return ""


def _shop_key(record: Mapping[str, Any], platform_field: str, shop_field: str) -> str:
    platform = text(_field(record, platform_field))
    shop = text(_field(record, shop_field))
    if platform and shop:
        return f"{platform}|{shop}"
    fields = record.get("fields") or {}
    for key, value in fields.items():
        if key.endswith(platform_field) and text(value.get("display_value")):
            platform = text(value.get("display_value"))
        if key.endswith(shop_field) and text(value.get("display_value")):
            shop = text(value.get("display_value"))
    if platform and shop:
        return f"{platform}|{shop}"
    return ""


def _shop_sales(
    grouped: Mapping[tuple[str, str], Mapping[str, Any]],
    *,
    sales_field: str,
    platform_field: str,
    shop_field: str,
    require_acquired_after: date | None = None,
    expected_unit: str | None = None,
) -> tuple[dict[str, float], dict[str, int]]:
    shops: dict[str, float] = {}
    conflicts: set[str] = set()
    unverified = 0
    missing = 0
    unit_mismatch = 0
    for record in grouped.values():
        shop = _shop_key(record, platform_field, shop_field)
        if not shop:
            missing += 1
            continue
        if record.get("flags") & {"partial_page", "page_limited", "truncated"}:
            unverified += 1
            continue
        if require_acquired_after is not None:
            acquired = record.get("acquired_at")
            if acquired is None or acquired.date() < require_acquired_after:
                unverified += 1
                continue
        status = _field_status(record, sales_field)
        if status not in ("observed", "zero"):
            missing += 1
            continue
        evidence_unit = _field_unit(record, sales_field)
        if expected_unit and evidence_unit and evidence_unit not in (expected_unit, "none"):
            unit_mismatch += 1
            continue
        value = _field_number(record, sales_field)
        if value is None:
            missing += 1
            continue
        if shop in shops and abs(shops[shop] - value) > 1e-9:
            conflicts.add(shop)
        shops[shop] = value
    for shop in conflicts:
        shops.pop(shop, None)
    return shops, {
        "conflicts": len(conflicts),
        "unverified_time": unverified,
        "missing_value": missing,
        "unit_mismatch": unit_mismatch,
    }


def build_mcp_estore_target(
    spec: Mapping[str, Any],
    subjects: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
    *,
    now: datetime | None = None,
) -> tuple[Target, list[Feature]]:
    definition = text(spec.get("definition"))
    unit = text(spec.get("unit"))
    kind = text(spec.get("kind") or "numeric")
    if not definition or not unit:
        raise ModelingDataError("MCP 历史目标必须提供独立业务定义和单位。")
    if kind not in ("numeric", "binary_increase"):
        raise ModelingDataError("MCP 店铺目标 kind 只能是 numeric 或 binary_increase。")
    if unit != "万元":
        raise ModelingDataError("店铺月销售金额接口单位为万元；target.unit 必须写“万元”，不做静默换算。")
    feature_month = text(spec.get("feature_month"))
    target_month = text(spec.get("target_month"))
    coverage_month = text(spec.get("coverage_month") or feature_month)
    if not feature_month or not target_month:
        raise ModelingDataError("MCP 店铺目标必须提供 feature_month 和 target_month。")
    feature_start, feature_end = month_bounds(feature_month)
    target_start, target_end = month_bounds(target_month)
    if target_month <= feature_month:
        raise ModelingDataError("MCP 目标的 target_month 必须晚于 feature_month。")
    if coverage_month != feature_month:
        raise ModelingDataError("MCP 固定店铺覆盖月必须等于 feature_month（冻结截点），不得用当前店铺反推。")
    current = now or datetime.now(timezone.utc)
    if current.date() <= target_end - __import__("datetime").timedelta(days=1):
        raise ModelingDataError("MCP 目标月份不是已结束的历史月份，不能用当前数据替代历史结果。", code="target_not_historical")
    feature_as_of_raw = text(spec.get("feature_as_of") or spec.get("known_by") or spec.get("features_as_of"))
    feature_as_of = parse_timestamp(feature_as_of_raw)
    if feature_as_of is None:
        raise ModelingDataError(
            "MCP 历史特征必须提供可审计的 feature_as_of（取得时点）；未声明时点不能回测历史结果。",
            code="feature_as_of_missing",
        )
    if feature_as_of < datetime.combine(feature_end, datetime.min.time(), tzinfo=timezone.utc):
        raise ModelingDataError("feature_as_of 早于特征月结束，特征月数据不可能完整。")
    if feature_as_of > datetime.combine(target_start, datetime.min.time(), tzinfo=timezone.utc):
        raise ModelingDataError("feature_as_of 必须不晚于目标月开始，晚取得的历史快照不能预测已发生的目标。")
    sales_field = text(spec.get("sales_field") or "shopSalesAmountSumMth")
    yoy_field = text(spec.get("yoy_field") or "shopSalesAmountSumMthYoy")
    platform_field = text(spec.get("platform_field") or "platform")
    shop_field = text(spec.get("shop_id_field") or "shopId")
    product_id = text(spec.get("product_id") or "684ad781d4819127431f9ff8")
    shop_list_product_id = text(spec.get("shop_list_product_id") or "684ad781d4819127431fa004")
    min_shops = max(1, int(spec.get("min_shops_per_subject", 1)))
    coverage_grouped, coverage_stats = _evidence_records(
        evidence,
        product_id=shop_list_product_id,
        wanted_month=coverage_month,
        as_of=feature_as_of,
    )
    shops_by_subject: dict[str, dict[str, Mapping[str, Any]]] = defaultdict(dict)
    partial_coverage: set[str] = set()
    for record in coverage_grouped.values():
        shop = _shop_key(record, platform_field, shop_field)
        subject_id = ""
        for candidate in record.get("fields", {}).values():
            if isinstance(candidate, Mapping):
                subject_id = text(candidate.get("entity_id"))
                if subject_id:
                    break
        if subject_id and record.get("flags") & {"partial_page", "page_limited", "truncated"}:
            partial_coverage.add(subject_id)
            continue
        if shop and subject_id:
            shops_by_subject[subject_id][shop] = record
    feature_grouped, feature_stats = _evidence_records(
        evidence,
        product_id=product_id,
        wanted_month=feature_month,
        as_of=feature_as_of,
    )
    feature_sales, feature_sales_stats = _shop_sales(
        feature_grouped,
        sales_field=sales_field,
        platform_field=platform_field,
        shop_field=shop_field,
        expected_unit=unit,
    )
    yoy_grouped, _ = _evidence_records(
        evidence,
        product_id=product_id,
        wanted_month=feature_month,
        as_of=feature_as_of,
    )
    yoy_by_shop: dict[str, float] = {}
    for record in yoy_grouped.values():
        shop = _shop_key(record, platform_field, shop_field)
        if not shop:
            continue
        number = _field_number(record, yoy_field)
        if number is not None:
            yoy_by_shop[shop] = number
    target_grouped, target_stats = _evidence_records(
        evidence,
        product_id=product_id,
        wanted_month=target_month,
    )
    target_sales, target_sales_stats = _shop_sales(
        target_grouped,
        sales_field=sales_field,
        platform_field=platform_field,
        shop_field=shop_field,
        require_acquired_after=target_end,
        expected_unit=unit,
    )
    values: dict[str, Any] = {}
    periods: dict[str, str] = {}
    missing: Counter[str] = Counter()
    reasons: dict[str, list[str]] = defaultdict(list)
    auto_features: dict[str, dict[str, Any]] = {
        "sales_current_month": {},
        "shop_count": {},
        "avg_shop_sales": {},
        "max_shop_sales": {},
        "platform_count": {},
        "sales_yoy_mean": {},
        "sales_concentration": {},
    }
    for subject in subjects:
        subject_id = str(subject["subject_id"])
        fixed = shops_by_subject.get(subject_id, {})
        if subject_id in partial_coverage:
            values[subject_id] = None
            missing["coverage_partial"] += 1
            reasons["coverage_partial"].append(subject_id)
            continue
        if len(fixed) < min_shops:
            values[subject_id] = None
            missing["coverage_missing"] += 1
            reasons["coverage_missing"].append(subject_id)
            continue
        fixed_keys = set(fixed)
        missing_feature = fixed_keys - set(feature_sales)
        missing_target = fixed_keys - set(target_sales)
        if missing_feature:
            values[subject_id] = None
            missing["feature_shop_month_missing"] += 1
            reasons["feature_shop_month_missing"].append(subject_id)
            continue
        if missing_target:
            values[subject_id] = None
            missing["target_shop_month_missing"] += 1
            reasons["target_shop_month_missing"].append(subject_id)
            continue
        current_total = sum(feature_sales[shop] for shop in fixed_keys)
        target_total = sum(target_sales[shop] for shop in fixed_keys)
        values[subject_id] = target_total if kind == "numeric" else (1 if target_total > current_total else 0)
        periods[subject_id] = target_month
        platform_count = sum(1 for shop in fixed_keys if "|" in shop and shop.split("|", 1)[0])
        auto_features["sales_current_month"][subject_id] = current_total
        auto_features["shop_count"][subject_id] = float(len(fixed_keys))
        auto_features["avg_shop_sales"][subject_id] = current_total / len(fixed_keys)
        auto_features["max_shop_sales"][subject_id] = max(feature_sales[shop] for shop in fixed_keys)
        auto_features["platform_count"][subject_id] = float(platform_count)
        auto_features["sales_concentration"][subject_id] = (
            max(feature_sales[shop] for shop in fixed_keys) / current_total if current_total > 0 else None
        )
        yoy_values = [yoy_by_shop[shop] for shop in fixed_keys if shop in yoy_by_shop]
        auto_features["sales_yoy_mean"][subject_id] = sum(yoy_values) / len(yoy_values) if yoy_values else None
    features = []
    labels = {
        "sales_current_month": ("sales_current_month", "销售额（特征月）", "万元"),
        "shop_count": ("shop_count", "店铺数", "家"),
        "avg_shop_sales": ("avg_shop_sales", "店均销售额（特征月）", "万元"),
        "max_shop_sales": ("max_shop_sales", "最大单店销售额（特征月）", "万元"),
        "platform_count": ("platform_count", "平台数", "个"),
        "sales_yoy_mean": ("sales_yoy_mean", "店均销售额同比（特征月）", "%"),
        "sales_concentration": ("sales_concentration", "最大单店销售集中度", "比例"),
    }
    for key, values_map in auto_features.items():
        name, label, feature_unit = labels[key]
        features.append(
            Feature(
                name=name,
                kind="numeric",
                unit=feature_unit,
                source=f"mcp_estore:{product_id}:{feature_month}",
                values=values_map,
                as_of=feature_as_of_raw,
                meta={"label": label, "feature_month": feature_month, "aggregation": key},
            )
        )
    target = Target(
        source="mcp_estore_sales",
        kind=kind,
        definition=definition,
        unit=unit,
        values=values,
        periods=periods,
        meta={
            "feature_month": feature_month,
            "target_month": target_month,
            "coverage_month": coverage_month,
            "feature_as_of": feature_as_of_raw,
            "product_id": product_id,
            "shop_list_product_id": shop_list_product_id,
            "sales_field": sales_field,
            "store_coverage": "frozen_at_feature_month",
            "point_in_time": {
                "feature_evidence_acquired_by": feature_as_of_raw,
                "late_feature_evidence_excluded": feature_stats.get("late_records_excluded", 0)
                + coverage_stats.get("late_records_excluded", 0),
                "target_evidence_acquired_after_target_month_start": True,
                "target_early_or_unknown_excluded": target_sales_stats.get("unverified_time", 0),
            },
            "coverage": {
                "subjects_with_fixed_stores": sum(1 for subject in subjects if shops_by_subject.get(str(subject["subject_id"]))),
                "shop_list_records": len(coverage_grouped),
                "feature_sales_records": len(feature_sales),
                "target_sales_records": len(target_sales),
                "feature_unverified_time": feature_sales_stats.get("unverified_time", 0),
                "feature_unit_mismatch": feature_sales_stats.get("unit_mismatch", 0),
                "target_unit_mismatch": target_sales_stats.get("unit_mismatch", 0),
            },
        },
        missing=dict(missing),
        status_reasons={key: value[:50] for key, value in reasons.items()},
    )
    return target, features


# ---------------------------------------------------------------------------
# Public assembly helpers
# ---------------------------------------------------------------------------


def load_files(settings: Mapping[str, Any], base_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    files: dict[str, dict[str, Any]] = {}
    for index, spec in enumerate(as_list(settings.get("files"))):
        if not isinstance(spec, Mapping):
            raise ModelingDataError("files 配置必须是对象列表。")
        file_id = text(spec.get("id")) or f"file_{index + 1}"
        if file_id in files:
            raise ModelingDataError(f"files 中的 id 重复：{file_id}。")
        files[file_id] = load_file(spec, base_dir=base_dir)
    return files


def build_dataset(
    report: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    settings: Mapping[str, Any],
) -> Dataset:
    files = load_files(settings, base_dir=Path.cwd())
    sample, subjects, warnings = build_subject_table(report, rows)
    core = core_analysis(report)
    profiles, _, _ = collect_report_rows(report)
    topics = [dict(item) for item in as_list(core.get("topics")) if isinstance(item, Mapping)]
    evidence = []
    coverage = []
    for container in (core.get("evidence"), report.get("evidence")):
        evidence.extend(dict(item) for item in as_list(container) if isinstance(item, Mapping))
    for container in (core.get("coverage"), report.get("coverage")):
        coverage.extend(dict(item) for item in as_list(container) if isinstance(item, Mapping))
    # The analysis layer may expose both core_analysis.evidence and a top-level
    # copy; count each wire record once.
    evidence = list({text(item.get("evidence_id")) or f"_e{index}": item for index, item in enumerate(evidence)}.values())
    coverage = list({text(item.get("coverage_id")) or f"_c{index}": item for index, item in enumerate(coverage)}.values())

    target_config = settings.get("target")
    target: Target | None = None
    auto_features: list[Feature] = []
    if isinstance(target_config, Mapping):
        source = text(target_config.get("source"))
        if source == "mcp_estore_sales":
            target, auto_features = build_mcp_estore_target(target_config, subjects, evidence)
        elif source in ("local_column", "file_column"):
            target = build_local_target(target_config, subjects, files=files)
        else:
            raise ModelingDataError(f"未知 target.source：{source or '空'}。")

    feature_config = settings.get("features") if isinstance(settings.get("features"), Mapping) else {}
    global_as_of = text(feature_config.get("as_of")) or None
    features: list[Feature] = []
    seen_names: set[str] = set()

    def add_feature(feature: Feature) -> None:
        if feature.name in seen_names:
            warnings.append(f"特征名重复，已忽略后者：{feature.name}。")
            return
        seen_names.add(feature.name)
        if not feature.as_of and global_as_of:
            feature.as_of = global_as_of
        features.append(feature)

    for feature in auto_features:
        add_feature(feature)
    for spec in as_list(feature_config.get("local_columns")):
        if isinstance(spec, str):
            spec = {"column": spec, "name": spec}
        if isinstance(spec, Mapping):
            add_feature(feature_from_local_column(spec, subjects, files=files))
    for spec in as_list(feature_config.get("profile_fields")):
        if isinstance(spec, str):
            spec = {"field": spec, "name": spec}
        if isinstance(spec, Mapping):
            add_feature(feature_from_profile(spec, subjects))
    for spec in as_list(feature_config.get("mcp_topics")):
        if isinstance(spec, Mapping):
            add_feature(feature_from_topics(spec, subjects, topics))
    for spec in as_list(feature_config.get("mcp_evidence")):
        if isinstance(spec, Mapping):
            add_feature(feature_from_evidence(spec, subjects, evidence))
    if not features:
        warnings.append("未配置任何特征列。")
    try:
        max_features = int(feature_config.get("max_features") or 0)
    except (TypeError, ValueError):
        max_features = 0
    if max_features > 0 and len(features) > max_features:
        dropped = [feature.name for feature in features[max_features:]]
        warnings.append(f"特征数超过 max_features={max_features}，按配置顺序忽略：{', '.join(dropped[:8])}。")
        features = features[:max_features]
    sample.update(
        {
            "feature_count": len(features),
            "feature_columns": [feature.name for feature in features],
        }
    )
    return Dataset(
        subjects=subjects,
        features=features,
        target=target,
        sample=sample,
        warnings=warnings,
        evidence=evidence,
        coverage=coverage,
        report=dict(report),
        rows=[dict(row) for row in rows],
        files=files,
    )


def leaked_feature_names(target_config: Mapping[str, Any] | None) -> set[str]:
    names: set[str] = set()
    if not isinstance(target_config, Mapping):
        return names
    for key in ("column",):
        if text(target_config.get(key)):
            names.add(text(target_config[key]))
    for key in ("sales_field", "yoy_field"):
        if text(target_config.get(key)):
            names.add(text(target_config[key]))
    return names


def target_availability_check(
    dataset: Dataset,
    target: Target,
    feature_config: Mapping[str, Any],
) -> tuple[dict[str, int], dict[str, Any], list[str]]:
    """Enforce explicit point-in-time availability for historical features."""
    warnings: list[str] = []
    excluded: Counter[str] = Counter()
    details: dict[str, Any] = {}
    as_of_raw = text(feature_config.get("as_of")) or None
    as_of_column = text(feature_config.get("as_of_column")) or None
    if target.source == "mcp_estore_sales":
        return dict(excluded), details, warnings
    if target.source not in ("local_column", "file_column"):
        return dict(excluded), details, warnings
    if not as_of_raw and not as_of_column:
        raise ModelingDataError(
            "本地历史目标建模必须提供 features.as_of 或 features.as_of_column（特征定义、取得时点或可用性说明），否则无法排除同期待预测目标泄漏。",
            code="feature_as_of_missing",
        )
    fixed_as_of = parse_timestamp(as_of_raw) if as_of_raw else None
    if as_of_raw and fixed_as_of is None:
        raise ModelingDataError("features.as_of 必须是可解析的日期时间。", code="feature_as_of_invalid")
    subject_by_id = {str(subject["subject_id"]): subject for subject in dataset.subjects}
    for subject_id, period in target.periods.items():
        if target.values.get(subject_id) is None:
            continue
        parsed = parse_period(period)
        if parsed is None:
            excluded["target_period_unparseable"] += 1
            continue
        period_start = datetime.fromisoformat(parsed[1]).replace(tzinfo=timezone.utc)
        as_of = fixed_as_of
        if as_of_column:
            subject = subject_by_id.get(subject_id)
            raw, _ = _local_values(subject, as_of_column) if subject else (None, 0)
            as_of = parse_timestamp(raw)
            if as_of is None:
                excluded["feature_as_of_missing"] += 1
                target.values[subject_id] = None
                target.missing["feature_as_of_missing"] = target.missing.get("feature_as_of_missing", 0) + 1
                continue
        if as_of is None:
            excluded["feature_as_of_missing"] += 1
            target.values[subject_id] = None
            target.missing["feature_as_of_missing"] = target.missing.get("feature_as_of_missing", 0) + 1
            continue
        if as_of >= period_start:
            excluded["feature_not_available_before_target"] += 1
            target.values[subject_id] = None
            target.missing["feature_not_available_before_target"] = target.missing.get("feature_not_available_before_target", 0) + 1
    details["features_as_of"] = as_of_raw
    details["features_as_of_column"] = as_of_column
    details["features_as_of_source"] = "features.as_of_column" if as_of_column else "features.as_of"
    details["same_period_or_late_feature_rows"] = excluded["feature_not_available_before_target"]
    details["feature_as_of_missing_rows"] = excluded["feature_as_of_missing"]
    if excluded:
        warnings.append("部分目标因特征可得时点缺失或不早于结果期而被剔除，未用当前数据倒推。")
    return dict(excluded), details, warnings
