#!/usr/bin/env python3
"""Local phases for the customer cohort profile Skill.

A phase binds to one local ledger and confirmation scope. Only an explicit
approved execution may run or resume its plan. Progress and the five sealed
views are read from the local ledger; reading an archived phase is offline.

The phase manifest, plan, dispatch intent, run state, pages and result metadata
are kept under the batch. Version 1 archives remain readable, never executable.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NoReturn

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import ROUTES, VIEWS, SkillError, digest, now, read_json, write_json  # noqa: E402

try:  # macOS/Linux; a missing fcntl only removes the cross-process guard.
    import fcntl  # type: ignore
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore


PHASE_SCHEMA = "customer-cohort-profile-phase/2"
ARCHIVE_PHASE_SCHEMA = "customer-cohort-profile-phase/1"
CHUNK_ROWS = 500
MAX_CHUNKS = 1000
MAX_PAGES_PER_VIEW = 10000
DEFAULT_PAGE_LIMIT = 200

OPERATIONS = {"base", "resolution", "topics"}
TERMINAL_RUN_STATES = {"succeeded", "partial", "failed", "cancelled"}
TERMINAL_VIEW_STATES = {
    "succeeded",
    "partial",
    "excluded",
    "no_upstream_needed",
}
FAILED_PHASE_STATES = {"failed", "blocked", "dispatch_unknown"}
NONTERMINAL_PHASE_STATES = {"new", "planned", "dispatch_intent", "executing", "downloading"}

EXECUTE_DEFINITIVE_ERRORS = {
    "invalid_argument",
    "plan_hash_mismatch",
    "plan_expired",
    "plan_not_executable",
    "limit_exceeded",
    "out_of_scope",
    "roster_incomplete",
    "no_applicable_subjects",
    "snapshot_not_found",
    "snapshot_expired",
    "run_not_found",
    "configuration_error",
}
DEFINITIVE_PAGE_ERRORS = {
    "snapshot_not_found",
    "snapshot_expired",
    "out_of_scope",
    "cursor_invalid",
    "invalid_response",
    "phase_corrupt",
    "pagination_limit",
}
DEFINITIVE_POLL_ERRORS = {
    "run_not_found",
    "plan_hash_mismatch",
    "snapshot_expired",
    "out_of_scope",
    "invalid_response",
}
VIEW_ORDER = tuple(VIEWS)

ROW_ID_RE = re.compile(r"^row_[A-Za-z0-9_-]{1,64}$")
BATCH_KEY_RE = re.compile(r"^batch_[A-Za-z0-9_-]{8,64}$")
CREDIT_CODE_RE = re.compile(r"^[0-9A-HJ-NP-RT-UW-Y]{18}$")
HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
PLAN_ID_RE = re.compile(r"^plan_[A-Za-z0-9_-]{8,64}$")
ROSTER_ID_RE = re.compile(r"^roster_[A-Za-z0-9_-]{8,64}$")
RUN_ID_RE = re.compile(r"^run_[A-Za-z0-9_-]{8,64}$")
SNAP_ID_RE = re.compile(r"^snap_[A-Za-z0-9_-]{8,64}$")
CURSOR_RE = re.compile(r"^cur_[A-Za-z0-9._~-]{8,512}$")
PAGE_FILE_RE = re.compile(r"^(\d{5})\.json$")


class PhaseError(SkillError):
    """Phase/workflow failure with a machine-readable, safe code."""

    def __init__(self, code: str, message: str, **details: Any):
        self.code = code
        self.details = details
        for key, value in details.items():
            setattr(self, key, value)
        super().__init__(message)


def _safe_text(value: Any, limit: int = 500) -> str:
    if not isinstance(value, str):
        return ""
    text = value.replace("\x00", "").strip()
    return text[:limit]


def _canonical_args(args: Any) -> dict[str, Any]:
    if not isinstance(args, Mapping):
        raise PhaseError("invalid_arguments", "阶段参数必须是 JSON 对象。")
    try:
        wire = json.dumps(
            dict(args),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        value = json.loads(wire)
    except (TypeError, ValueError):
        raise PhaseError("invalid_arguments", "阶段参数必须是可序列化为 JSON 的对象。") from None
    if not isinstance(value, dict):
        raise PhaseError("invalid_arguments", "阶段参数必须是 JSON 对象。")
    return value


def _prepare_rows(rows: Any) -> list[dict[str, Any]]:
    if isinstance(rows, (str, bytes, bytearray, Mapping)):
        raise PhaseError("invalid_rows", "名单必须是行对象数组。")
    try:
        items = list(rows)
    except TypeError:
        raise PhaseError("invalid_rows", "名单必须是行对象数组。") from None
    if not items:
        raise PhaseError("invalid_rows", "名单不能为空。")
    if len(items) > CHUNK_ROWS * MAX_CHUNKS:
        raise PhaseError("invalid_rows", f"名单超过 {CHUNK_ROWS * MAX_CHUNKS} 行上限。")
    prepared: list[dict[str, Any]] = []
    seen_row_ids: set[str] = set()
    for index, raw in enumerate(items, 1):
        if not isinstance(raw, Mapping):
            raise PhaseError("invalid_rows", f"第 {index} 行不是对象。")
        row_id = _safe_text(raw.get("row_id"), 80)
        if not ROW_ID_RE.fullmatch(row_id):
            raise PhaseError("invalid_rows", f"第 {index} 行 row_id 格式不合法。")
        if row_id in seen_row_ids:
            raise PhaseError("invalid_rows", f"row_id 重复：{row_id}；请保证每行身份稳定且唯一。")
        seen_row_ids.add(row_id)

        name_value = raw.get("enterprise_name")
        if name_value is not None and not isinstance(name_value, str):
            raise PhaseError("invalid_rows", f"{row_id} 的 enterprise_name 必须是字符串。")
        name = (name_value or "").strip()
        code_value = raw.get("social_credit_code")
        if code_value is not None and not isinstance(code_value, str):
            raise PhaseError("invalid_rows", f"{row_id} 的 social_credit_code 必须是字符串。")
        code = (code_value or "").strip().upper()
        if len(name) > 300:
            raise PhaseError("invalid_rows", f"{row_id} 的 enterprise_name 超过 300 字符。")
        if code and not CREDIT_CODE_RE.fullmatch(code):
            raise PhaseError("invalid_rows", f"{row_id} 的统一社会信用代码格式不合法。")
        if not name and not code:
            raise PhaseError("invalid_rows", f"{row_id} 至少需要企业名称或统一社会信用代码。")

        body: dict[str, Any] = {"row_id": row_id}
        if name:
            body["enterprise_name"] = name
        if code:
            body["social_credit_code"] = code
        if "source_row_number" in raw:
            source = raw.get("source_row_number")
            if isinstance(source, bool) or not isinstance(source, int) or not 1 <= source <= 10_000_000:
                raise PhaseError("invalid_rows", f"{row_id} 的 source_row_number 无效。")
            body["source_row_number"] = source
        prepared.append(body)
    return prepared


def _batch_key(value: Any, rows: Sequence[dict[str, Any]]) -> str:
    if value is None or value == "":
        return "batch_" + digest({"rows": list(rows)}).split(":", 1)[1][:32]
    if not isinstance(value, str) or not BATCH_KEY_RE.fullmatch(value.strip()):
        raise PhaseError("invalid_batch_key", "batch_key 必须以 batch_ 开头并使用允许的字符。")
    return value.strip()


def _chunks(rows: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    return [list(rows[i:i + CHUNK_ROWS]) for i in range(0, len(rows), CHUNK_ROWS)]


def _validate_receipt(
    receipt: Any,
    *,
    batch_key: str,
    chunk_index: int,
    chunk_count: int,
) -> dict[str, Any]:
    if not isinstance(receipt, dict):
        raise PhaseError("invalid_response", "名单分块回执格式异常。")
    if receipt.get("batch_key") != batch_key or receipt.get("chunk_count") != chunk_count:
        raise PhaseError("invalid_response", "名单分块回执与本批次不一致。")
    if receipt.get("chunk_index") != chunk_index:
        raise PhaseError("invalid_response", "名单分块回执顺序异常。")
    status = receipt.get("status")
    if status not in {"partial", "complete"}:
        raise PhaseError("invalid_response", "名单分块状态异常。")
    if not isinstance(receipt.get("content_hash"), str) or not HASH_RE.fullmatch(receipt["content_hash"]):
        raise PhaseError("invalid_response", "名单分块内容哈希异常。")
    for key in ("accepted_rows", "duplicate_rows", "rejected_rows"):
        value = receipt.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise PhaseError("invalid_response", "名单分块计数异常。")
    rejected = receipt.get("rejected")
    if not isinstance(rejected, list) or not all(isinstance(item, dict) for item in rejected):
        raise PhaseError("invalid_response", "名单分块拒绝明细异常。")
    if len(rejected) != receipt["rejected_rows"]:
        raise PhaseError("invalid_response", "名单分块拒绝计数不一致。")
    if status == "complete":
        roster_id = receipt.get("roster_id")
        if not isinstance(roster_id, str) or not ROSTER_ID_RE.fullmatch(roster_id):
            raise PhaseError("invalid_response", "名单完成回执缺少 roster_id。")
    else:
        next_index = receipt.get("next_chunk_index")
        if isinstance(next_index, bool) or not isinstance(next_index, int):
            raise PhaseError("invalid_response", "名单部分回执缺少下一分块序号。")
        if not 1 <= next_index <= chunk_count:
            raise PhaseError("invalid_response", "名单部分回执的下一分块序号越界。")
        if "roster_id" in receipt:
            raise PhaseError("invalid_response", "名单部分回执不应包含 roster_id。")
    return receipt


async def _stage_impl(task: Any, rows: Any, batch_key: str | None = None) -> str:
    """Stage only identity columns in local, content-checked chunks."""
    prepared = _prepare_rows(rows)
    key = _batch_key(batch_key, prepared)
    chunks = _chunks(prepared)
    if len(chunks) > MAX_CHUNKS:
        raise PhaseError("invalid_rows", "名单分块数超过本地上限。")

    rejected_total = 0
    rejected_codes: set[str] = set()
    roster_id: str | None = None
    for index, chunk in enumerate(chunks, 1):
        receipt = await task.stage_roster({
            "batch_key": key,
            "chunk_index": index,
            "chunk_count": len(chunks),
            "rows": chunk,
        })
        receipt = _validate_receipt(
            receipt,
            batch_key=key,
            chunk_index=index,
            chunk_count=len(chunks),
        )
        rejected_total += int(receipt["rejected_rows"])
        for item in receipt["rejected"]:
            code = item.get("code")
            if isinstance(code, str):
                rejected_codes.add(code)
        if receipt["status"] == "complete":
            candidate = str(receipt["roster_id"])
            if roster_id is not None and candidate != roster_id:
                raise PhaseError("invalid_response", "同一批次返回了不同 roster_id。")
            roster_id = candidate

    if roster_id is None:
        raise PhaseError("upload_stalled", "名单分块未全部完成；请检查本地批次状态。")
    if rejected_total:
        codes = "、".join(sorted(rejected_codes)) or "未分类"
        raise PhaseError(
            "roster_rejected_rows",
            f"名单未完整接收：{rejected_total} 行被拒收（{codes}）。"
            "本地账本仅保留有效行；请修正后使用新批次。",
            roster_id=roster_id,
            rejected_rows=rejected_total,
            rejected_codes=sorted(rejected_codes),
        )
    return roster_id


async def stage(task: Any, rows: Any, batch_key: str | None = None) -> str:
    """Public stage entry point; always raises SkillError/PhaseError safely."""
    try:
        return await _stage_impl(task, rows, batch_key)
    except SkillError:
        raise
    except Exception:
        raise PhaseError("internal_error", "名单本地暂存失败；未发起查询。") from None


# ---------------------------------------------------------------------------
# Phase files and guards
# ---------------------------------------------------------------------------


def _phase_path(phase_dir: Any) -> Path:
    path = Path(phase_dir)
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        raise PhaseError("phase_io", "不能创建阶段目录；请检查路径与权限。") from None
    if not path.is_dir():
        raise PhaseError("phase_io", "阶段路径不是目录。")
    return path


def _read_optional_json(path: Path) -> Any:
    if not path.is_file():
        return None
    return read_json(path)


def _manifest_path(phase_dir: Path) -> Path:
    return phase_dir / "phase.json"


def _plan_path(phase_dir: Path) -> Path:
    return phase_dir / "plan.json"


def _run_path(phase_dir: Path) -> Path:
    return phase_dir / "run.json"


def _intent_path(phase_dir: Path) -> Path:
    return phase_dir / "execute-intent.json"


def _result_path(phase_dir: Path) -> Path:
    return phase_dir / "result.json"


def _load_manifest(phase_dir: Path) -> dict[str, Any] | None:
    data = _read_optional_json(_manifest_path(phase_dir))
    if data is None:
        return None
    if not isinstance(data, dict) or data.get("schema_version") not in (PHASE_SCHEMA, ARCHIVE_PHASE_SCHEMA):
        raise PhaseError("phase_corrupt", "阶段清单缺失或版本不兼容。")
    for key in ("operation", "stage", "input_digest", "backend_id", "status"):
        if key not in data:
            raise PhaseError("phase_corrupt", "阶段清单缺少绑定字段。")
    return data


def _new_manifest(operation: str, input_digest: str, backend_id: str) -> dict[str, Any]:
    created = now()
    return {
        "schema_version": PHASE_SCHEMA,
        "operation": operation,
        "stage": operation,
        "input_digest": input_digest,
        "backend_id": backend_id,
        "status": "new",
        "created_at": created,
        "updated_at": created,
        "plan_id": None,
        "plan_hash": None,
        "snapshot_id": None,
        "result_snapshot_id": None,
        "result_state": None,
        "result_complete": False,
        "planned_products": [],
        "products_with_estimate": [],
        "run_id": None,
        "run_state": None,
        "exclude_only": False,
        "no_upstream_needed": False,
        "executed": False,
        "error": None,
        "last_error": None,
    }


def _save_manifest(phase_dir: Path, manifest: dict[str, Any]) -> None:
    manifest["updated_at"] = now()
    write_json(_manifest_path(phase_dir), manifest)


def _check_binding(
    manifest: Mapping[str, Any],
    *,
    operation: str,
    input_digest: str,
    backend_id: str,
) -> None:
    if manifest.get("schema_version") != PHASE_SCHEMA:
        raise PhaseError("legacy_phase", "旧版阶段仅可离线查看；请使用新批次。")
    if manifest.get("operation") != operation or manifest.get("stage") != operation:
        raise PhaseError(
            "phase_context_mismatch",
            "阶段目录绑定了其他操作；请使用新的阶段目录。",
        )
    if manifest.get("input_digest") != input_digest:
        raise PhaseError(
            "phase_context_mismatch",
            "阶段目录绑定了其他输入上下文；请使用新的阶段目录。",
        )
    if manifest.get("backend_id") != backend_id:
        raise PhaseError("phase_context_mismatch", "阶段与本地账本的 MCP 连接配置不一致；未继续查询。")


@contextmanager
def _phase_lock(phase_dir: Path):
    lock_path = phase_dir / ".phase.lock"
    try:
        handle = lock_path.open("a+", encoding="utf-8")
    except OSError:
        raise PhaseError("phase_io", "不能打开阶段锁文件。") from None
    try:
        if fcntl is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise PhaseError("phase_busy", "该阶段目录正被另一个进程使用。") from None
            except OSError:
                raise PhaseError("phase_io", "不能锁定阶段目录。") from None
        yield
    finally:
        if fcntl is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def _backend_identity(task: Any) -> str:
    value = task.backend_identity()
    if not isinstance(value, str) or not HASH_RE.fullmatch(value):
        raise PhaseError("phase_context_mismatch", "本地任务的 MCP 连接绑定无效。")
    return value


# ---------------------------------------------------------------------------
# Plan and run validation
# ---------------------------------------------------------------------------


def _normalize_operation(operation: Any) -> str:
    if not isinstance(operation, str) or operation.strip() not in OPERATIONS:
        raise PhaseError(
            "invalid_operation",
            "只支持 base、resolution 和 topics 本地阶段。",
        )
    return operation.strip()


def _validate_plan(plan: Any, operation: str) -> dict[str, Any]:
    if not isinstance(plan, dict):
        raise PhaseError("invalid_response", "计划返回格式异常。")
    required = (
        "plan_id",
        "plan_hash",
        "stage",
        "executable",
        "expires_at",
        "roster_id",
        "snapshot_id",
        "scope",
        "estimate",
        "limits",
        "blockers",
    )
    for key in required:
        if key not in plan:
            raise PhaseError("invalid_response", f"计划缺少字段：{key}。")
    if plan.get("stage") != operation:
        raise PhaseError("invalid_response", "计划阶段与操作不一致。")
    if not isinstance(plan.get("plan_id"), str) or not PLAN_ID_RE.fullmatch(plan["plan_id"]):
        raise PhaseError("invalid_response", "计划 plan_id 格式异常。")
    if not isinstance(plan.get("plan_hash"), str) or not HASH_RE.fullmatch(plan["plan_hash"]):
        raise PhaseError("invalid_response", "计划 plan_hash 格式异常。")
    if not isinstance(plan.get("roster_id"), str) or not plan["roster_id"].startswith("roster_"):
        raise PhaseError("invalid_response", "计划 roster_id 格式异常。")
    if not isinstance(plan.get("snapshot_id"), str) or not SNAP_ID_RE.fullmatch(plan["snapshot_id"]):
        raise PhaseError("invalid_response", "计划 snapshot_id 格式异常。")
    if not isinstance(plan.get("executable"), bool):
        raise PhaseError("invalid_response", "计划 executable 字段异常。")
    if not isinstance(plan.get("expires_at"), str):
        raise PhaseError("invalid_response", "计划缺少有效期。")
    _parse_time(plan["expires_at"])
    if not isinstance(plan.get("scope"), dict):
        raise PhaseError("invalid_response", "计划范围格式异常。")
    if not isinstance(plan.get("estimate"), dict) or not isinstance(plan.get("limits"), dict):
        raise PhaseError("invalid_response", "计划估算或限额格式异常。")
    blockers = plan.get("blockers")
    if not isinstance(blockers, list) or not all(isinstance(item, dict) for item in blockers):
        raise PhaseError("invalid_response", "计划阻断项格式异常。")
    if plan["executable"] and blockers:
        raise PhaseError("invalid_response", "可执行计划不应包含阻断项。")
    if not plan["executable"] and not blockers:
        raise PhaseError("invalid_response", "不可执行计划必须说明阻断项。")
    if "product_ids" in plan["scope"] and not isinstance(plan["scope"]["product_ids"], list):
        raise PhaseError("invalid_response", "计划产品范围格式异常。")
    return plan


def _parse_time(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise PhaseError("invalid_response", "计划有效期格式异常。") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _plan_expired(plan: Mapping[str, Any]) -> bool:
    return _parse_time(str(plan["expires_at"])) <= datetime.now(timezone.utc)


def _blocker_codes(plan: Mapping[str, Any]) -> list[str]:
    codes = {
        str(item.get("code"))
        for item in plan.get("blockers", [])
        if isinstance(item, dict) and item.get("code")
    }
    return sorted(codes)


def _only_no_applicable(plan: Mapping[str, Any]) -> bool:
    codes = _blocker_codes(plan)
    return bool(codes) and all(code == "no_applicable_subjects" for code in codes)


def _estimate_items(plan: Mapping[str, Any]) -> list[Any]:
    estimate = plan.get("estimate")
    products = estimate.get("products") if isinstance(estimate, dict) else None
    return products if isinstance(products, list) else []


def _plan_products(plan: Mapping[str, Any]) -> list[str]:
    scope = plan.get("scope")
    values = scope.get("product_ids") if isinstance(scope, dict) else None
    if not isinstance(values, list) or not values:
        values = [
            item.get("product_id")
            for item in _estimate_items(plan)
            if isinstance(item, dict) and isinstance(item.get("product_id"), str)
        ]
    result: list[str] = []
    for value in values:
        if isinstance(value, str) and value not in result:
            result.append(value)
    return result


def _estimated_products(plan: Mapping[str, Any]) -> list[str]:
    result: list[str] = []
    for item in _estimate_items(plan):
        if not isinstance(item, dict) or not isinstance(item.get("product_id"), str):
            continue
        calls = item.get("estimated_calls")
        if isinstance(calls, bool) or not isinstance(calls, int) or calls <= 0:
            continue
        if item["product_id"] not in result:
            result.append(item["product_id"])
    return result


def _validate_run(run: Any, plan: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(run, dict):
        raise PhaseError("invalid_response", "运行状态格式异常。")
    for key in ("run_id", "plan_id", "plan_hash", "state", "progress", "usage"):
        if key not in run:
            raise PhaseError("invalid_response", f"运行状态缺少字段：{key}。")
    if not isinstance(run.get("run_id"), str) or not RUN_ID_RE.fullmatch(run["run_id"]):
        raise PhaseError("invalid_response", "运行 run_id 格式异常。")
    if run.get("plan_id") != plan.get("plan_id") or run.get("plan_hash") != plan.get("plan_hash"):
        raise PhaseError("plan_hash_mismatch", "运行与冻结计划不一致。")
    if run.get("state") not in {
        "queued", "running", "partial", "succeeded", "failed", "cancelled"
    }:
        raise PhaseError("invalid_response", "运行状态值异常。")
    if not isinstance(run.get("progress"), dict) or not isinstance(run.get("usage"), dict):
        raise PhaseError("invalid_response", "运行进度或用量格式异常。")
    if run["state"] in {"succeeded", "partial"} and not isinstance(run.get("result"), dict):
        raise PhaseError("invalid_response", "终态运行缺少结果快照。")
    return run


def _run_terminal(run: Mapping[str, Any]) -> bool:
    return run.get("state") in TERMINAL_RUN_STATES


def _run_error(run: Mapping[str, Any]) -> tuple[str, str]:
    error = run.get("error")
    if isinstance(error, dict):
        code = error.get("code")
        message = _safe_text(error.get("message"), 500) or "运行失败。"
        return (code if isinstance(code, str) else "run_failed"), message
    return "run_failed", "运行失败但没有可读原因。"


def _run_max_calls(run: Mapping[str, Any] | None, plan: Mapping[str, Any]) -> int:
    if isinstance(run, dict):
        usage = run.get("usage")
        if isinstance(usage, dict):
            value = usage.get("max_calls")
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
    limits = plan.get("limits")
    value = limits.get("max_calls") if isinstance(limits, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 1


def _run_calls_used(run: Mapping[str, Any] | None) -> int:
    if isinstance(run, dict):
        usage = run.get("usage")
        if isinstance(usage, dict):
            value = usage.get("calls_used")
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
    return 0


# ---------------------------------------------------------------------------
# Immutable page pager
# ---------------------------------------------------------------------------


def _pages_dir(phase_dir: Path, view: str) -> Path:
    return phase_dir / "pages" / view


def _read_pages(phase_dir: Path, view: str) -> list[dict[str, Any]]:
    directory = _pages_dir(phase_dir, view)
    if not directory.is_dir():
        return []
    entries = sorted(
        path for path in directory.iterdir()
        if path.is_file() and PAGE_FILE_RE.fullmatch(path.name)
    )
    pages: list[dict[str, Any]] = []
    for expected, path in enumerate(entries, 1):
        match = PAGE_FILE_RE.fullmatch(path.name)
        assert match is not None
        if int(match.group(1)) != expected:
            raise PhaseError("phase_corrupt", f"{view} 页面序号不连续。")
        try:
            data = read_json(path)
        except SkillError:
            raise PhaseError("phase_corrupt", f"{view} 页面无法读取。") from None
        if not isinstance(data, dict):
            raise PhaseError("phase_corrupt", f"{view} 页面内容损坏。")
        pages.append(data)
    return pages


def _validate_page(
    page: Any,
    *,
    snapshot_id: str,
    view: str,
) -> dict[str, Any]:
    if not isinstance(page, dict):
        raise PhaseError("invalid_response", "分页返回格式异常。")
    for key in ("snapshot_id", "view", "limit", "returned", "has_more", "records"):
        if key not in page:
            raise PhaseError("invalid_response", f"分页返回缺少字段：{key}。")
    if page.get("snapshot_id") != snapshot_id:
        raise PhaseError("out_of_scope", "分页快照与阶段绑定不一致。")
    if page.get("view") != view:
        raise PhaseError("out_of_scope", "分页视图与请求不一致。")
    limit = page.get("limit")
    returned = page.get("returned")
    records = page.get("records")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise PhaseError("invalid_response", "分页 limit 异常。")
    if isinstance(returned, bool) or not isinstance(returned, int) or returned < 0:
        raise PhaseError("invalid_response", "分页 returned 异常。")
    if not isinstance(records, list) or len(records) != returned:
        raise PhaseError("invalid_response", "分页记录数与 returned 不一致。")
    if returned > limit:
        raise PhaseError("invalid_response", "分页记录数超过 limit。")
    if not all(isinstance(record, dict) for record in records):
        raise PhaseError("invalid_response", "分页记录包含非对象。")
    has_more = page.get("has_more")
    if not isinstance(has_more, bool):
        raise PhaseError("invalid_response", "分页 has_more 异常。")
    if has_more:
        cursor = page.get("next_cursor")
        if not isinstance(cursor, str) or not CURSOR_RE.fullmatch(cursor):
            raise PhaseError("invalid_response", "分页缺少合法 next_cursor。")
    elif "next_cursor" in page:
        raise PhaseError("invalid_response", "末页不应包含 next_cursor。")
    if "coverage_note" in page and not isinstance(page["coverage_note"], str):
        raise PhaseError("invalid_response", "分页 coverage_note 异常。")
    return page


def _collect_views(
    phase_dir: Path,
    expected_snapshot: str | None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]], str | None]:
    views: dict[str, list[dict[str, Any]]] = {}
    summary: dict[str, dict[str, Any]] = {}
    found_snapshot = expected_snapshot

    for view in VIEW_ORDER:
        pages = _read_pages(phase_dir, view)
        records: list[dict[str, Any]] = []
        for page in pages:
            page_snapshot = page.get("snapshot_id")
            if not isinstance(page_snapshot, str):
                raise PhaseError("phase_corrupt", f"{view} 页面缺少快照引用。")
            if found_snapshot is None:
                found_snapshot = page_snapshot
            elif page_snapshot != found_snapshot:
                raise PhaseError("out_of_scope", "阶段页面混用了不同快照。")
            validated = _validate_page(page, snapshot_id=page_snapshot, view=view)
            records.extend(validated["records"])
        last = pages[-1] if pages else None
        complete = bool(last is not None and last.get("has_more") is False)
        summary[view] = {
            "page_count": len(pages),
            "record_count": len(records),
            "complete": complete,
            "next_cursor": last.get("next_cursor") if last and last.get("has_more") else None,
            "limit": last.get("limit") if last else None,
        }
        views[view] = records
    return views, summary, found_snapshot


def _write_page(phase_dir: Path, view: str, ordinal: int, page: dict[str, Any]) -> None:
    path = _pages_dir(phase_dir, view) / f"{ordinal:05d}.json"
    if path.is_file():
        existing = read_json(path)
        if not isinstance(existing, dict) or digest(existing) != digest(page):
            raise PhaseError("phase_corrupt", f"{view} 的第 {ordinal} 页已存在且内容不同。")
        return
    write_json(path, page)


def _default_page_limit(plan: Mapping[str, Any]) -> int:
    limits = plan.get("limits")
    value = limits.get("max_page_size", DEFAULT_PAGE_LIMIT) if isinstance(limits, dict) else DEFAULT_PAGE_LIMIT
    if isinstance(value, bool) or not isinstance(value, int):
        value = DEFAULT_PAGE_LIMIT
    return min(200, max(1, value))


async def _ensure_views(
    task: Any,
    phase_dir: Path,
    snapshot_id: str,
    plan: Mapping[str, Any],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    views: dict[str, list[dict[str, Any]]] = {}
    summary: dict[str, dict[str, Any]] = {}
    default_limit = _default_page_limit(plan)

    for view in VIEW_ORDER:
        pages = _read_pages(phase_dir, view)
        records: list[dict[str, Any]] = []
        for page in pages:
            validated = _validate_page(page, snapshot_id=snapshot_id, view=view)
            records.extend(validated["records"])
        if pages:
            last = pages[-1]
            complete = last.get("has_more") is False
            cursor = last.get("next_cursor") if last.get("has_more") else None
            limit = int(last["limit"])
            ordinal = len(pages) + 1
        else:
            complete = False
            cursor = None
            limit = default_limit
            ordinal = 1
        seen_cursors: set[str] = set()
        while not complete:
            args: dict[str, Any] = {
                "snapshot_id": snapshot_id,
                "view": view,
                "limit": limit,
            }
            if cursor:
                args["cursor"] = cursor
            page = await task.read_page(args)
            validated = _validate_page(page, snapshot_id=snapshot_id, view=view)
            if validated["has_more"] and validated.get("next_cursor") == cursor:
                raise PhaseError("invalid_response", "分页游标未前进，拒绝重复页面。")
            _write_page(phase_dir, view, ordinal, validated)
            pages.append(validated)
            records.extend(validated["records"])
            if validated["has_more"]:
                next_cursor = validated["next_cursor"]
                if next_cursor in seen_cursors:
                    raise PhaseError("invalid_response", "分页游标重复，拒绝无限翻页。")
                seen_cursors.add(next_cursor)
                cursor = next_cursor
                limit = int(validated["limit"])
                ordinal += 1
                if ordinal > MAX_PAGES_PER_VIEW:
                    raise PhaseError("pagination_limit", "单视图页数超过本地安全上限。")
            else:
                complete = True
        summary[view] = {
            "page_count": len(pages),
            "record_count": len(records),
            "complete": complete,
            "next_cursor": None,
            "limit": limit,
        }
        views[view] = records
    return views, summary


# ---------------------------------------------------------------------------
# Result derivation
# ---------------------------------------------------------------------------


def _analyze_views(views: Mapping[str, list[dict[str, Any]]]) -> dict[str, Any]:
    counts = {view: len(views.get(view, [])) for view in VIEW_ORDER}
    coverage_states = {"covered": 0, "empty": 0, "not_queried": 0, "not_applicable": 0, "error": 0}
    evidence_statuses: dict[str, int] = {}
    evidence_by_product: dict[str, int] = {}
    queried: set[str] = set()
    fetched: set[str] = set()

    for record in views.get("coverage", []):
        if not isinstance(record, dict):
            continue
        state = record.get("state")
        if isinstance(state, str) and state in coverage_states:
            coverage_states[state] += 1
        product_id = record.get("product_id")
        if not isinstance(product_id, str) or not product_id:
            continue
        if state in {"covered", "empty", "error"}:
            queried.add(product_id)
        if state in {"covered", "empty"}:
            fetched.add(product_id)

    for record in views.get("evidence", []):
        if not isinstance(record, dict):
            continue
        status = record.get("status")
        if isinstance(status, str):
            evidence_statuses[status] = evidence_statuses.get(status, 0) + 1
        product_id = record.get("product_id")
        if not isinstance(product_id, str) or not product_id:
            continue
        evidence_by_product[product_id] = evidence_by_product.get(product_id, 0) + 1
        if status not in {"not_queried", "not_applicable"}:
            queried.add(product_id)
        if status not in {"error", "not_queried", "not_applicable"}:
            fetched.add(product_id)

    return {
        "counts": counts,
        "coverage_states": coverage_states,
        "evidence_statuses": dict(sorted(evidence_statuses.items())),
        "evidence_by_product": evidence_by_product,
        "products_queried": sorted(queried),
        "products": sorted(fetched),
    }


def _query_tools(products: Sequence[str]) -> list[str]:
    return [ROUTES[pid]["tool_name"] for pid in products if pid in ROUTES]


def _build_result_meta(
    *,
    plan: Mapping[str, Any],
    context: Mapping[str, Any],
    run: Mapping[str, Any] | None,
    views: Mapping[str, list[dict[str, Any]]],
    summary: Mapping[str, Mapping[str, Any]],
    backend_id: str,
    mode: str | None,
) -> dict[str, Any]:
    analysis = _analyze_views(views)
    state = str(context.get("state") or (run or {}).get("state") or "failed")
    complete_hint = bool(context.get("complete"))
    pages_complete = all(
        bool(summary.get(view, {}).get("complete")) for view in VIEW_ORDER
    )
    complete = bool(pages_complete and complete_hint)
    run_result = run.get("result") if isinstance(run, Mapping) else None
    if not isinstance(run_result, dict):
        run_result = {}
    snapshot_id = context.get("snapshot_id") or run_result.get("snapshot_id")
    planned_products = _plan_products(plan)
    executed = bool(context.get("executed"))
    observed_products = analysis["products"]
    phase_products = [pid for pid in planned_products if pid in observed_products] if executed else []
    phase_queried = (
        [pid for pid in planned_products if pid in analysis["products_queried"]]
        if executed else []
    )
    warnings: list[str] = []
    if not pages_complete:
        warnings.append("五视图分页尚未全部归档完成；不得当作完整结果。")
    if state == "partial":
        warnings.append("运行仅取得部分覆盖；缺口以 coverage 状态为准，不得当作零。")
    run_err = (run or {}).get("error") if isinstance(run, Mapping) else None
    if isinstance(run_err, Mapping) and run_err.get("code") == "billing_unknown":
        unc_n = int(run_result.get("uncertain_dispatches") or 1)
        warnings.append(
            f"存在 {unc_n} 笔计费状态未知的上游派发已隔离保留（未重发）；本次交付严格基于已完成证据。"
        )
    if analysis["coverage_states"].get("error", 0):
        warnings.append("存在 error 覆盖记录；失败项未按空值处理。")
    if context.get("exclude_only") or context.get("no_upstream_needed"):
        warnings.append("本阶段为非执行结果：仅应用确权/排除，未触发上游查询。")
    if context.get("executed") and not phase_products and planned_products:
        warnings.append("已执行但未取得计划范围内的产品证据；请检查 coverage，不得当作零。")
    run_metrics: dict[str, Any] = {
        "state": state,
        "progress": (run or {}).get("progress", {}),
        "usage": (run or {}).get("usage", {
            "calls_used": 0,
            "max_calls": _run_max_calls(run, plan),
        }),
        "created_at": (run or {}).get("created_at"),
        "updated_at": (run or {}).get("updated_at"),
        "error": (run or {}).get("error"),
        "result": (run or {}).get("result"),
    }
    return {
        "stage": plan.get("stage"),
        "state": state,
        "complete": complete,
        "partial": not complete,
        "snapshot_id": snapshot_id,
        "run_id": (run or {}).get("run_id"),
        "plan_id": plan.get("plan_id"),
        "plan_hash": plan.get("plan_hash"),
        "calls_used": _run_calls_used(run),
        "max_calls": _run_max_calls(run, plan),
        "products": phase_products,
        "products_queried": phase_queried,
        "query_tools": _query_tools(phase_queried),
        "observed_products": observed_products,
        "planned_products": planned_products,
        "products_with_estimate": _estimated_products(plan),
        "counts": analysis["counts"],
        "page_counts": {
            view: int(summary.get(view, {}).get("page_count", 0)) for view in VIEW_ORDER
        },
        "views_complete": {
            view: bool(summary.get(view, {}).get("complete")) for view in VIEW_ORDER
        },
        "coverage_states": analysis["coverage_states"],
        "evidence_statuses": analysis["evidence_statuses"],
        "product_evidence_counts": dict(sorted(analysis["evidence_by_product"].items())),
        "run_metrics": run_metrics,
        "exclude_only": bool(context.get("exclude_only")),
        "no_upstream_needed": bool(context.get("no_upstream_needed")),
        "executed": bool(context.get("executed")),
        "backend_id": backend_id,
        "mode": mode,
        "generated_at": now(),
        "warnings": warnings,
    }


def _fallback_result_meta(manifest: Mapping[str, Any]) -> dict[str, Any]:
    state = manifest.get("result_state") or manifest.get("status") or "unknown"
    return {
        "stage": manifest.get("stage"),
        "state": state,
        "complete": False,
        "partial": True,
        "snapshot_id": manifest.get("result_snapshot_id") or manifest.get("snapshot_id"),
        "run_id": manifest.get("run_id"),
        "plan_id": manifest.get("plan_id"),
        "plan_hash": manifest.get("plan_hash"),
        "calls_used": 0,
        "max_calls": 1,
        "products": [],
        "products_queried": [],
        "observed_products": [],
        "planned_products": list(manifest.get("planned_products") or []),
        "products_with_estimate": list(manifest.get("products_with_estimate") or []),
        "counts": {view: 0 for view in VIEW_ORDER},
        "page_counts": {view: 0 for view in VIEW_ORDER},
        "views_complete": {view: False for view in VIEW_ORDER},
        "coverage_states": {},
        "evidence_statuses": {},
        "product_evidence_counts": {},
        "run_metrics": {"state": state},
        "exclude_only": bool(manifest.get("exclude_only")),
        "no_upstream_needed": bool(manifest.get("no_upstream_needed")),
        "executed": bool(manifest.get("executed")),
        "backend_id": manifest.get("backend_id"),
        "mode": None,
        "generated_at": now(),
        "warnings": ["尚未从页面重建结果清单。"],
    }


def _load_phase_impl(phase_dir: Any) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Read an archived phase from disk; never sends an MCP request or writes.

    Works for complete and already-marked partial results.  Page files are the
    canonical views; ``result.json`` only supplies metadata and run metrics.
    """
    phase = Path(phase_dir)
    manifest = _load_manifest(phase)
    if manifest is None:
        raise PhaseError("phase_not_found", "阶段目录缺少 phase.json。")
    expected = manifest.get("result_snapshot_id") or manifest.get("snapshot_id")
    views, summary, found_snapshot = _collect_views(
        phase,
        str(expected) if isinstance(expected, str) and expected else None,
    )
    result = _read_optional_json(_result_path(phase))
    if result is None:
        result_meta = _fallback_result_meta(manifest)
    elif isinstance(result, dict):
        result_meta = dict(result)
    else:
        raise PhaseError("phase_corrupt", "result.json 内容损坏。")
    analysis = _analyze_views(views)
    pages_complete = all(bool(summary[view]["complete"]) for view in VIEW_ORDER)
    complete = bool(result_meta.get("complete")) and pages_complete
    planned_products = list(
        result_meta.get("planned_products")
        or manifest.get("planned_products")
        or []
    )
    executed = bool(result_meta.get("executed", manifest.get("executed")))
    observed_products = analysis["products"]
    phase_products = (
        [pid for pid in planned_products if pid in observed_products]
        if executed else []
    )
    phase_queried = (
        [pid for pid in planned_products if pid in analysis["products_queried"]]
        if executed else []
    )
    warnings = [
        str(item) for item in result_meta.get("warnings", [])
        if isinstance(item, str)
    ]
    if not pages_complete:
        message = "五视图分页未全部归档；本地结果仅覆盖已取得的页面。"
        if message not in warnings:
            warnings.append(message)
    if result_meta.get("state") == "succeeded" and not complete:
        message = "清单标记为成功但本地页面不完整；请重新检查归档状态。"
        if message not in warnings:
            warnings.append(message)
    result_meta.update(
        counts=analysis["counts"],
        page_counts={
            view: int(summary[view]["page_count"]) for view in VIEW_ORDER
        },
        views_complete={
            view: bool(summary[view]["complete"]) for view in VIEW_ORDER
        },
        products=phase_products,
        products_queried=phase_queried,
        observed_products=observed_products,
        coverage_states=analysis["coverage_states"],
        evidence_statuses=analysis["evidence_statuses"],
        product_evidence_counts=dict(sorted(analysis["evidence_by_product"].items())),
        complete=complete,
        partial=not complete,
        snapshot_id=found_snapshot or result_meta.get("snapshot_id"),
        warnings=warnings,
        source="phase-cache",
    )
    if manifest["schema_version"] == PHASE_SCHEMA:
        result_meta["query_tools"] = _query_tools(phase_queried)
    result_meta.setdefault("planned_products", planned_products)
    result_meta.setdefault("products_with_estimate", list(manifest.get("products_with_estimate") or []))
    result_meta.setdefault("products", phase_products)
    result_meta.setdefault("run_id", manifest.get("run_id"))
    return views, result_meta


def load_phase(phase_dir: Any) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Public local cache read; malformed phases raise a safe PhaseError."""
    try:
        return _load_phase_impl(phase_dir)
    except SkillError:
        raise
    except Exception:
        raise PhaseError("phase_corrupt", "读取阶段结果失败；请检查阶段目录。") from None


# ---------------------------------------------------------------------------
# Failure / terminal helpers
# ---------------------------------------------------------------------------


def _set_plan_fields(manifest: dict[str, Any], plan: Mapping[str, Any]) -> None:
    manifest.update(
        plan_id=plan.get("plan_id"),
        plan_hash=plan.get("plan_hash"),
        stage=plan.get("stage"),
        snapshot_id=plan.get("snapshot_id"),
        planned_products=_plan_products(plan),
        products_with_estimate=_estimated_products(plan),
        plan_executable=bool(plan.get("executable")),
    )


def _set_run_fields(manifest: dict[str, Any], run: Mapping[str, Any]) -> None:
    manifest.update(
        run_id=run.get("run_id"),
        run_state=run.get("state"),
    )


def _note_error(phase: Path, manifest: dict[str, Any], code: str, message: str) -> None:
    manifest["last_error"] = {"code": code, "message": _safe_text(message, 500)}
    _save_manifest(phase, manifest)


def _mark_failed(
    phase: Path,
    manifest: dict[str, Any],
    code: str,
    message: str,
    *,
    dispatch_unknown: bool = False,
) -> None:
    manifest["status"] = "dispatch_unknown" if dispatch_unknown else "failed"
    manifest["error"] = {"code": code, "message": _safe_text(message, 500)}
    manifest["last_error"] = None
    _save_manifest(phase, manifest)


def _mark_blocked(phase: Path, manifest: dict[str, Any], plan: Mapping[str, Any]) -> None:
    codes = _blocker_codes(plan)
    code_list = "、".join(codes) or "plan_not_executable"
    manifest["status"] = "blocked"
    manifest["error"] = {
        "code": "plan_not_executable",
        "message": f"计划不可执行（{code_list}）；未发起上游查询。",
    }
    _save_manifest(phase, manifest)


def _mark_dispatch_unknown(phase: Path, manifest: dict[str, Any]) -> None:
    _mark_failed(
        phase,
        manifest,
        "dispatch_unknown",
        "未能在原本地账本核实该运行；已保留派发意图，不会重发。"
        "请勿清空账本或为规避未知计费另起请求。",
        dispatch_unknown=True,
    )


def _raise_phase_error(manifest: Mapping[str, Any]) -> NoReturn:
    value = manifest.get("error")
    error = value if isinstance(value, dict) else {}
    code = error.get("code")
    message = _safe_text(error.get("message"), 500) or "阶段已终止，未自动重试。"
    raise PhaseError(code if isinstance(code, str) else "phase_failed", message)


def _context_from_manifest(
    manifest: Mapping[str, Any],
    run: Mapping[str, Any] | None,
) -> dict[str, Any]:
    return {
        "state": manifest.get("result_state") or (run or {}).get("state") or "unknown",
        "complete": bool(manifest.get("result_complete")),
        "snapshot_id": manifest.get("result_snapshot_id"),
        "run": run,
        "exclude_only": bool(manifest.get("exclude_only")),
        "no_upstream_needed": bool(manifest.get("no_upstream_needed")),
        "executed": bool(manifest.get("executed")),
    }


# ---------------------------------------------------------------------------
# Poll / download / execute
# ---------------------------------------------------------------------------


def _save_run(phase: Path, run: Mapping[str, Any]) -> None:
    existing = _read_optional_json(_run_path(phase))
    if existing is not None:
        if not isinstance(existing, dict):
            raise PhaseError("phase_corrupt", "run.json 内容损坏。")
        if existing.get("run_id") != run.get("run_id"):
            raise PhaseError("phase_context_mismatch", "阶段目录已绑定其他运行。")
    write_json(_run_path(phase), dict(run))


async def _poll_until_terminal(
    task: Any,
    phase: Path,
    plan: Mapping[str, Any],
    manifest: dict[str, Any],
    run: Mapping[str, Any],
) -> dict[str, Any]:
    if _run_terminal(run):
        return dict(run)
    interval = task.settings.poll_interval_seconds
    timeout = task.settings.poll_timeout_seconds
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    current = dict(run)
    while not _run_terminal(current):
        remaining = deadline - loop.time()
        if remaining <= 0:
            message = "运行仍在进行；已保留 run_id，可稍后用同一确认范围续办；不会重发结果未明的查询。"
            _note_error(phase, manifest, "poll_timeout", message)
            raise PhaseError("poll_timeout", message)
        await asyncio.sleep(min(interval, remaining) if interval > 0 else 0)
        try:
            updated = await task.get_run({"run_id": current["run_id"]})
        except Exception as exc:
            code = getattr(exc, "code", "poll_failed") if isinstance(exc, SkillError) else "poll_failed"
            message = (_safe_text(str(exc), 500) if isinstance(exc, SkillError) else "") or "本地运行状态暂不可读。"
            if code in DEFINITIVE_POLL_ERRORS:
                _mark_failed(phase, manifest, code, message)
            else:
                manifest["status"] = "executing"
                manifest["last_error"] = {"code": code, "message": message}
                _save_manifest(phase, manifest)
            raise PhaseError(code, message) from None
        _validate_run(updated, plan)
        if updated.get("run_id") != current.get("run_id"):
            _mark_failed(phase, manifest, "invalid_response", "运行引用在轮询中发生变化。")
            raise PhaseError("invalid_response", "运行引用在轮询中发生变化。")
        _save_run(phase, updated)
        _set_run_fields(manifest, updated)
        manifest["last_error"] = None
        manifest["status"] = "executing"
        _save_manifest(phase, manifest)
        current = dict(updated)
    return current


async def _archive_and_finish(
    task: Any,
    phase: Path,
    plan: Mapping[str, Any],
    manifest: dict[str, Any],
    context: Mapping[str, Any],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    snapshot_id = context.get("snapshot_id")
    if not isinstance(snapshot_id, str) or not SNAP_ID_RE.fullmatch(snapshot_id):
        _mark_failed(phase, manifest, "invalid_response", "结果快照引用缺失。")
        raise PhaseError("invalid_response", "结果快照引用缺失。")
    manifest["result_snapshot_id"] = snapshot_id
    manifest["result_state"] = context.get("state")
    manifest["result_complete"] = bool(context.get("complete"))
    manifest["exclude_only"] = bool(context.get("exclude_only"))
    manifest["no_upstream_needed"] = bool(context.get("no_upstream_needed"))
    manifest["executed"] = bool(context.get("executed"))
    manifest["status"] = "downloading"
    manifest["error"] = None
    _save_manifest(phase, manifest)

    try:
        views, summary = await _ensure_views(task, phase, snapshot_id, plan)
    except Exception as exc:
        code = getattr(exc, "code", "page_failed") if isinstance(exc, SkillError) else "page_failed"
        message = (_safe_text(str(exc), 500) if isinstance(exc, SkillError) else "") or "读取本地结果页失败；未按空结果处理。"
        if code in DEFINITIVE_PAGE_ERRORS:
            _mark_failed(phase, manifest, code, message)
        else:
            manifest["last_error"] = {"code": code, "message": message}
            _save_manifest(phase, manifest)
        raise PhaseError(code, message) from None

    run = context.get("run") if isinstance(context.get("run"), dict) else None
    result_meta = _build_result_meta(
        plan=plan,
        context=context,
        run=run,
        views=views,
        summary=summary,
        backend_id=str(manifest.get("backend_id") or ""),
        mode=task.settings.transport,
    )
    write_json(_result_path(phase), result_meta)
    manifest["status"] = str(result_meta["state"])
    manifest["complete"] = bool(result_meta["complete"])
    manifest["counts"] = result_meta["counts"]
    manifest["finished_at"] = now()
    manifest["error"] = None
    manifest["last_error"] = None
    _save_manifest(phase, manifest)
    return views, result_meta


async def _finish_run(
    task: Any,
    phase: Path,
    plan: Mapping[str, Any],
    manifest: dict[str, Any],
    run: Mapping[str, Any],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    _validate_run(run, plan)
    state = str(run["state"])
    if state in {"failed", "cancelled"}:
        code, message = _run_error(run)
        if state == "cancelled" and code == "run_failed":
            code = "cancelled"
        _mark_failed(phase, manifest, code, message)
        raise PhaseError(code, message)
    if state not in {"succeeded", "partial"}:
        _mark_failed(phase, manifest, "invalid_response", "运行未进入可读取的终态。")
        raise PhaseError("invalid_response", "运行未进入可读取的终态。")
    result = run.get("result")
    if not isinstance(result, dict):
        _mark_failed(phase, manifest, "invalid_response", "运行缺少结果快照。")
        raise PhaseError("invalid_response", "运行缺少结果快照。")
    snapshot_id = result.get("snapshot_id")
    if not isinstance(snapshot_id, str) or not SNAP_ID_RE.fullmatch(snapshot_id):
        _mark_failed(phase, manifest, "invalid_response", "运行结果快照引用异常。")
        raise PhaseError("invalid_response", "运行结果快照引用异常。")
    result_complete = result.get("complete")
    if not isinstance(result_complete, bool):
        _mark_failed(phase, manifest, "invalid_response", "运行结果完整性标记异常。")
        raise PhaseError("invalid_response", "运行结果完整性标记异常。")
    if state == "succeeded" and not result_complete:
        _mark_failed(phase, manifest, "invalid_response", "成功运行标记为不完整。")
        raise PhaseError("invalid_response", "成功运行标记为不完整。")
    if state == "partial" and result_complete:
        _mark_failed(phase, manifest, "invalid_response", "部分运行标记为完整。")
        raise PhaseError("invalid_response", "部分运行标记为完整。")
    context = {
        "state": state,
        "complete": bool(state == "succeeded" and result_complete),
        "snapshot_id": snapshot_id,
        "run": dict(run),
        "exclude_only": False,
        "no_upstream_needed": False,
        "executed": True,
    }
    return await _archive_and_finish(task, phase, plan, manifest, context)


def _resolution_context(args: Mapping[str, Any], plan: Mapping[str, Any]) -> dict[str, Any]:
    decisions = args.get("decisions")
    exclude_only = isinstance(decisions, list) and bool(decisions) and all(
        isinstance(item, dict) and item.get("action") == "exclude"
        for item in decisions
    )
    return {
        "state": "excluded" if exclude_only else "no_upstream_needed",
        "complete": True,
        "snapshot_id": plan.get("snapshot_id"),
        "run": None,
        "exclude_only": exclude_only,
        "no_upstream_needed": True,
        "executed": False,
    }


def _execution_payload(plan: Mapping[str, Any]) -> dict[str, Any]:
    return {"plan_id": plan["plan_id"], "plan_hash": plan["plan_hash"]}


def _intent_binding(plan: Mapping[str, Any], manifest: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **_execution_payload(plan),
        "input_digest": manifest["input_digest"],
        "backend_id": manifest["backend_id"],
    }


async def _execute_or_resume(
    task: Any,
    phase: Path,
    plan: Mapping[str, Any],
    manifest: dict[str, Any],
    *,
    resume_only: bool = False,
    expected_run_id: str | None = None,
) -> dict[str, Any]:
    payload = _execution_payload(plan)
    try:
        if resume_only:
            run = await task.execute_plan(payload, resume_only=True, expected_run_id=expected_run_id)
        else:
            run = await task.execute_plan(payload)
        _validate_run(run, plan)
        if expected_run_id is not None and run["run_id"] != expected_run_id:
            raise PhaseError("phase_context_mismatch", "本地运行与已保存引用不一致。")
    except SkillError as exc:
        code = getattr(exc, "code", "")
        if resume_only and code == "run_not_found":
            _mark_dispatch_unknown(phase, manifest)
            _raise_phase_error(manifest)
        if code in EXECUTE_DEFINITIVE_ERRORS or code == "billing_unknown":
            _mark_failed(phase, manifest, code, str(exc))
            raise
        # The transaction may already have created the run. Preserve its intent;
        # a later authorized continuation may only look up that existing run.
        message = "本地运行尚未核实；已保留原派发意图，不会新建运行重试。"
        _note_error(phase, manifest, "dispatch_unknown", message)
        raise PhaseError("dispatch_unknown", message) from None
    _save_run(phase, run)
    _set_run_fields(manifest, run)
    manifest["status"] = "executing"
    manifest["last_error"] = None
    _save_manifest(phase, manifest)
    return run


async def _execute_stage_impl(
    task: Any,
    operation: str,
    args: Mapping[str, Any],
    phase_dir: Any,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Freeze a local plan, execute or resume only that run, archive the views."""
    op = _normalize_operation(operation)
    safe_args = _canonical_args(args)
    phase = _phase_path(phase_dir)
    with _phase_lock(phase):
        backend_id = _backend_identity(task)
        input_digest = digest({"operation": op, "args": safe_args})
        manifest = _load_manifest(phase)
        if manifest is None:
            artifacts = (_plan_path(phase), _run_path(phase), _intent_path(phase), _result_path(phase), phase / "pages")
            if any(path.exists() or path.is_symlink() for path in artifacts):
                raise PhaseError("phase_corrupt", "阶段清单缺失；已保留原有取数记录，不会新建计划。")
            manifest = _new_manifest(op, input_digest, backend_id)
            _save_manifest(phase, manifest)
        else:
            _check_binding(manifest, operation=op, input_digest=input_digest, backend_id=backend_id)

        status = manifest["status"]
        if status in TERMINAL_VIEW_STATES:
            return load_phase(phase)
        if status in FAILED_PHASE_STATES:
            _raise_phase_error(manifest)
        if status not in NONTERMINAL_PHASE_STATES:
            raise PhaseError("phase_corrupt", "阶段状态无法识别。")

        plan = _read_optional_json(_plan_path(phase))
        run = _read_optional_json(_run_path(phase))
        intent = _read_optional_json(_intent_path(phase))
        if plan is None:
            if status != "new" or manifest.get("plan_id") or intent is not None or run is not None:
                raise PhaseError("phase_corrupt", "已绑定的阶段缺少原计划；不会重新生成。")
            try:
                plan = await task.plan(op, safe_args)
            except SkillError as exc:
                _note_error(phase, manifest, getattr(exc, "code", "plan_failed"), str(exc))
                raise
            _validate_plan(plan, op)
            write_json(_plan_path(phase), plan)
        else:
            _validate_plan(plan, op)
        if status == "new" and not manifest.get("plan_id") and intent is None and run is None:
            _set_plan_fields(manifest, plan)
            status = manifest["status"] = "planned"
            _save_manifest(phase, manifest)
        if (manifest.get("plan_id") != plan["plan_id"]
                or manifest.get("plan_hash") != plan["plan_hash"]
                or manifest.get("snapshot_id") != plan["snapshot_id"]):
            raise PhaseError("phase_context_mismatch", "阶段与原计划绑定不一致；不会恢复查询。")

        expected = manifest.get("run_id")
        if run is not None:
            _validate_run(run, plan)
            if expected is not None and run["run_id"] != expected:
                raise PhaseError("phase_context_mismatch", "已保存的运行引用不一致；不会恢复查询。")
            expected = run["run_id"]
        if intent is not None or run is not None or status in {"dispatch_intent", "executing"}:
            fields = _intent_binding(plan, manifest)
            if not isinstance(intent, dict) or any(intent.get(k) != v for k, v in fields.items()):
                raise PhaseError("phase_context_mismatch", "原派发意图缺失或不符；不会恢复查询。")
            if expected is not None and (not isinstance(expected, str) or not RUN_ID_RE.fullmatch(expected)):
                raise PhaseError("phase_corrupt", "保存的运行引用无效；不会恢复查询。")
            if run is None or not _run_terminal(run):
                run = await _execute_or_resume(
                    task, phase, plan, manifest, resume_only=True, expected_run_id=expected
                )
            run = await _poll_until_terminal(task, phase, plan, manifest, run)
            return await _finish_run(task, phase, plan, manifest, run)

        if status == "downloading":
            # Exclusion-only resolution has a sealed snapshot but no execution.
            if not manifest.get("result_snapshot_id") or expected is not None or manifest.get("executed"):
                raise PhaseError("phase_corrupt", "本地归档缺少结果快照或原运行；不会启动新查询。")
            return await _archive_and_finish(task, phase, plan, manifest, _context_from_manifest(manifest, None))

        if not plan["executable"]:
            if op == "resolution" and _only_no_applicable(plan):
                return await _archive_and_finish(task, phase, plan, manifest, _resolution_context(safe_args, plan))
            _mark_blocked(phase, manifest, plan)
            _raise_phase_error(manifest)
        if _plan_expired(plan):
            message = "本地冻结计划已过期；未执行。"
            _mark_failed(phase, manifest, "plan_expired", message)
            raise PhaseError("plan_expired", message)

        write_json(_intent_path(phase), {**_intent_binding(plan, manifest), "created_at": now()})
        manifest["status"] = "dispatch_intent"
        _save_manifest(phase, manifest)
        run = await _execute_or_resume(task, phase, plan, manifest)
        run = await _poll_until_terminal(task, phase, plan, manifest, run)
        return await _finish_run(task, phase, plan, manifest, run)


def load_partial_snapshot(
    state_dir: Any,
    *,
    snapshot_id: str | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Offline read-only extraction of a sealed partial/failed snapshot without modifying the ledger."""
    import sqlite3
    from portrait_task.store import Store

    state = Path(state_dir)
    db_path = state / "portrait-queries.sqlite3"
    if not db_path.is_file():
        raise PhaseError("snapshot_not_found", "本地批次账本不存在；无法离线提取部分快照。")

    # Locate candidate run.json / phase.json metadata for the target or latest sealed snapshot.
    phases_root = state / "phases"
    chosen_run: dict[str, Any] | None = None
    chosen_plan: dict[str, Any] | None = None
    chosen_phase: Path | None = None
    if phases_root.is_dir():
        candidates: list[tuple[str, Path, dict[str, Any], dict[str, Any] | None]] = []
        for pdir in phases_root.iterdir():
            if not pdir.is_dir():
                continue
            rfile = pdir / "run.json"
            if not rfile.is_file():
                continue
            try:
                rdoc = read_json(rfile)
            except SkillError:
                continue
            if not isinstance(rdoc, dict):
                continue
            rres = rdoc.get("result")
            if not isinstance(rres, dict) or not isinstance(rres.get("snapshot_id"), str):
                continue
            if snapshot_id is not None and rres["snapshot_id"] != snapshot_id:
                continue
            pdoc = _read_optional_json(pdir / "plan.json")
            candidates.append((str(rdoc.get("updated_at") or ""), pdir, rdoc, pdoc))
        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            _, chosen_phase, chosen_run, chosen_plan = candidates[0]

    target_sid = snapshot_id or (
        chosen_run["result"]["snapshot_id"]
        if isinstance(chosen_run, dict) and isinstance(chosen_run.get("result"), dict)
        else None
    )

    try:
        conn = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("SELECT 1 FROM snapshots LIMIT 1").fetchone()
    except sqlite3.OperationalError:
        conn = sqlite3.connect(db_path.as_uri() + "?mode=ro&immutable=1", uri=True)
        conn.row_factory = sqlite3.Row

    try:
        if target_sid is None:
            row = conn.execute(
                "SELECT id FROM snapshots WHERE sealed=1 ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            if row is None:
                raise PhaseError("snapshot_not_found", "本地账本中没有已封存的可交付快照。")
            target_sid = str(row["id"])
        snap = conn.execute(
            "SELECT * FROM snapshots WHERE id=? AND sealed=1", (target_sid,)
        ).fetchone()
        if snap is None:
            raise PhaseError("snapshot_not_found", "指定快照不存在或尚未封存，不能离线交付。")

        views: dict[str, list[dict[str, Any]]] = {
            view: [record for _, record in Store.records(conn, target_sid, view)]
            for view in VIEW_ORDER
        }
        run_row = conn.execute(
            "SELECT * FROM execution_runs WHERE snapshot_id=? ORDER BY updated_at DESC LIMIT 1",
            (target_sid,),
        ).fetchone()
        uncertain_cnt = 0
        done_pages = 0
        if run_row is not None:
            uncertain_cnt = int(conn.execute(
                "SELECT COUNT(*) FROM execution_dispatches WHERE run_id=? "
                "AND (state IN ('inflight','uncertain') OR error_code='billing_unknown')",
                (run_row["id"],),
            ).fetchone()[0] or 0)
            done_pages = int(conn.execute(
                "SELECT COUNT(*) FROM execution_dispatches WHERE run_id=? "
                "AND state IN ('done','reused')",
                (run_row["id"],),
            ).fetchone()[0] or 0)
    finally:
        conn.close()

    if not any(views.values()):
        raise PhaseError("snapshot_not_found", "已封存快照中没有可交付的证据视图。")

    analysis = _analyze_views(views)
    stage_name = (
        (chosen_plan or {}).get("stage")
        or (run_row["stage"] if run_row is not None else None)
        or "base"
    )
    warnings = [
        "离线部分快照交付：本次严格基于账本中已封存完成的证据出报告，未修改账本且未重发任何查询。"
    ]
    if uncertain_cnt > 0:
        warnings.append(
            f"原运行存在 {uncertain_cnt} 笔计费状态未知派发（已保留锁定，未重发）；请以本次已确权企业数作为分母，勿外推全名单。"
        )
    if analysis["coverage_states"].get("error", 0):
        warnings.append("存在 error 覆盖记录；失败项未按空值处理。")

    result_meta: dict[str, Any] = {
        "stage": stage_name,
        "state": "partial",
        "complete": False,
        "partial": True,
        "snapshot_id": target_sid,
        "run_id": (chosen_run or {}).get("run_id") or (run_row["id"] if run_row is not None else None),
        "plan_id": (chosen_run or {}).get("plan_id") or (run_row["plan_id"] if run_row is not None else None),
        "plan_hash": (chosen_run or {}).get("plan_hash") or (run_row["plan_hash"] if run_row is not None else None),
        "calls_used": _run_calls_used(chosen_run) if chosen_run else done_pages,
        "max_calls": _run_max_calls(chosen_run, chosen_plan or {}) if chosen_run else max(done_pages, 1),
        "products": analysis["products"],
        "products_queried": analysis["products_queried"],
        "query_tools": _query_tools(analysis["products_queried"]),
        "observed_products": analysis["products"],
        "planned_products": _plan_products(chosen_plan or {}),
        "products_with_estimate": _estimated_products(chosen_plan or {}),
        "counts": analysis["counts"],
        "page_counts": {view: (1 if views[view] else 0) for view in VIEW_ORDER},
        "views_complete": {view: True for view in VIEW_ORDER},
        "coverage_states": analysis["coverage_states"],
        "evidence_statuses": analysis["evidence_statuses"],
        "product_evidence_counts": dict(sorted(analysis["evidence_by_product"].items())),
        "uncertain_dispatches": uncertain_cnt,
        "phase": f"phases/{chosen_phase.name}" if chosen_phase is not None else None,
        "warnings": warnings,
    }
    return views, result_meta


def phase_has_failed_billing_unknown(phase_dir: Any) -> bool:
    """Return True if an existing phase ended failed due to billing_unknown (eligible for --skip-uncertain continuation)."""
    phase = Path(phase_dir)
    manifest = _load_manifest(phase)
    if not isinstance(manifest, dict) or manifest.get("status") != "failed":
        return False
    err = manifest.get("error")
    return isinstance(err, dict) and err.get("code") == "billing_unknown"


async def execute_stage(
    task: Any,
    operation: str,
    args: Mapping[str, Any],
    phase_dir: Any,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Public local entry point; converts unexpected exceptions to safe errors."""
    try:
        return await _execute_stage_impl(task, operation, args, phase_dir)
    except SkillError:
        raise
    except Exception:
        raise PhaseError(
            "internal_error",
            "阶段执行失败；已保留本地状态，未自动重试。",
        ) from None


# ---------------------------------------------------------------------------
# Local-only CLI
# ---------------------------------------------------------------------------


def _phase_summary(result_meta: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "stage",
        "state",
        "complete",
        "partial",
        "snapshot_id",
        "run_id",
        "plan_id",
        "plan_hash",
        "calls_used",
        "max_calls",
        "products",
        "products_queried",
        "observed_products",
        "planned_products",
        "products_with_estimate",
        "counts",
        "page_counts",
        "views_complete",
        "exclude_only",
        "no_upstream_needed",
        "executed",
        "warnings",
    )
    return {key: result_meta.get(key) for key in keys}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Customer cohort phase workflow utilities.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    load = subparsers.add_parser(
        "load-phase",
        help="Read archived views from a phase directory without any MCP request.",
    )
    load.add_argument("--phase-dir", required=True)
    load.add_argument(
        "--output",
        help="Optional explicit path to export {views,result_meta}; no implicit views copy is written.",
    )
    args = parser.parse_args(argv)
    try:
        views, result_meta = load_phase(args.phase_dir)
    except SkillError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    summary = {"ok": True, **_phase_summary(result_meta)}
    if args.output:
        write_json(args.output, {"views": views, "result_meta": result_meta})
        summary["output"] = str(Path(args.output))
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
