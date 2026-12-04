"""Bind one local batch to the verified single-query MCP client."""
from __future__ import annotations

import asyncio
import fcntl
import json
import os
import re
import sqlite3
import stat
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from .common import ROUTES, Fault, Settings, digest, pack, uid
from .execution import Engine
from .planning import Planner
from .store import DATABASE_AUXILIARIES, Store, private_file

DATABASE_NAME = 'portrait-queries.sqlite3'
MARKER_NAME = 'portrait-queries.json'
LEDGER_SCHEMA = 'portrait-query-ledger/1'
PHASE_SCHEMA = 'customer-cohort-profile-phase/2'
CATALOG_DIGEST = digest(ROUTES)
# Explicit server faults and received-but-malformed responses have known billing/delivery semantics.
# Timeout/cancellation, transport disconnects and unrecognized MCP errors remain billing_unknown.
_QUERY_FAULTS = {
    'invalid_argument': ('invalid_argument', '查询参数不符合该产品契约。'),
    'invalid_arguments': ('invalid_argument', '查询参数不符合该产品契约。'),
    'configuration_error': ('configuration_error', '数据 MCP 未配置可用上游。'),
    'live_disabled': ('configuration_error', '数据 MCP 未启用真实查询。'),
    'upstream_unavailable': ('upstream_unavailable', '上游暂不可用，本次未取得结果。'),
    'upstream_denied': ('upstream_denied', '上游拒绝访问，请检查产品权限。'),
    'upstream_rejected': ('upstream_rejected', '上游拒绝了本次查询。'),
    'upstream_schema_error': ('upstream_schema_error', '上游已返回响应但业务数据结构不符合契约（非计费未知），未按空结果处理。'),
    'invalid_response': ('invalid_response', 'MCP 已返回响应但格式不符合契约（非计费未知），未按空结果处理。'),
}


def _billing_unknown(diagnostics: dict | None = None):
    return Fault(
        'billing_unknown',
        '查询未取得可核验结果；是否计费待核，不会自动重发。',
        billing_confirmed=False,
        diagnostics=diagnostics,
    )


def _response_summary(value) -> tuple[str, int]:
    """Safe structural summary of a received response: type name & approximate byte length only."""
    rtype = type(value).__name__
    if isinstance(value, dict):
        keys = ','.join(sorted(str(k)[:24] for k in value.keys())[:6])
        rtype = f'dict[{keys}]' if keys else 'dict[]'
    try:
        rbytes = len(json.dumps(value, ensure_ascii=False, default=str).encode('utf-8'))
    except Exception:
        rbytes = -1
    return rtype[:80], rbytes


def _private_state(state: Path, *, required: bool):
    try:
        entry = state.lstat()
    except FileNotFoundError:
        if required:
            raise Fault('ledger_unavailable', '本地批次状态目录缺失。') from None
        return False
    if (not stat.S_ISDIR(entry.st_mode) or entry.st_uid != os.getuid()
            or stat.S_IMODE(entry.st_mode) != 0o700):
        raise Fault('ledger_unavailable', '本地批次状态目录必须由当前用户持有，权限为 0700。')
    return True


def _present(path: Path):
    # Unlike exists(), detect dangling symlinks as artifacts.
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _legacy_batch():
    return Fault('legacy_batch', '旧工作流批次仅供离线读取；不迁移、不续查。新任务请新建批次。')


def _local_directory(path: Path):
    entry = path.lstat()
    if not stat.S_ISDIR(entry.st_mode) or entry.st_uid != os.getuid():
        raise Fault('ledger_unavailable', '本地阶段目录路径或权限无效；未取数。')


def _check_phase_versions(state: Path):
    """A new ledger must not make mixed-in old phases eligible for queries."""
    phases = state / 'phases'
    valid_phases = set()
    try:
        if _present(phases):
            _local_directory(phases)
            for phase in phases.iterdir():
                _local_directory(phase)
                manifest = phase / 'phase.json'
                if not private_file(manifest):
                    # A crash before writing the first manifest can leave only
                    # the lock; no plan or result could be associated yet.
                    if any(p.name != '.phase.lock' for p in phase.iterdir()):
                        raise _legacy_batch()
                    continue
                with manifest.open(encoding='utf-8') as stream:
                    record = json.load(stream)
                if not isinstance(record, dict) or record.get('schema_version') != PHASE_SCHEMA:
                    raise _legacy_batch()
                valid_phases.add(f'phases/{phase.name}')
        refs = [state / 'latest.json'] if _present(state / 'latest.json') else []
        enriched = state / 'enriched'
        if _present(enriched):
            _local_directory(enriched)
            refs.extend(enriched.glob('*.json'))
        for ref in refs:
            private_file(ref, required=True)
            with ref.open(encoding='utf-8') as stream:
                record = json.load(stream)
            if not isinstance(record, dict) or not isinstance(record.get('phase'), str) or record['phase'] not in valid_phases:
                raise _legacy_batch()
    except (UnicodeError, ValueError):
        raise Fault('ledger_unavailable', '本地阶段或快照引用已损坏；未取数。') from None


def _inspect_batch(state: Path) -> str | None:
    if not _private_state(state, required=False):
        return None
    marker = state / MARKER_NAME
    database = state / DATABASE_NAME
    has_marker = private_file(marker)
    has_database = private_file(database)
    if has_marker != has_database:
        raise Fault('ledger_unavailable', '本批账本或标记缺失；不会重新建立或取数。')
    for suffix in DATABASE_AUXILIARIES:
        if private_file(state / (DATABASE_NAME + suffix)) and not has_database:
            raise Fault('ledger_unavailable', '本批只剩部分账本文件；不会重新建立或取数。')
    if (any(_present(state / name) for name in ('service.sqlite3', 'portrait.sqlite3'))
            or _present(state.parent / 'service.sqlite3')):
        raise _legacy_batch()
    if not has_marker:
        old_paths = ('phases', 'latest.json', 'enriched')
        if any(_present(state / name) for name in old_paths) or any(state.glob('submitted-*.json')):
            raise _legacy_batch()
        return None
    _check_phase_versions(state)
    try:
        with marker.open(encoding='utf-8') as stream:
            # A marker contains only the schema and a short random identifier.
            doc = json.loads(stream.read(1025))
        valid = (
            isinstance(doc, dict) and set(doc) == {'schema', 'ledger_id'}
            and doc['schema'] == LEDGER_SCHEMA and isinstance(doc['ledger_id'], str)
            and re.fullmatch(r'ledger_[0-9a-f]{32}', doc['ledger_id'])
        )
        if valid:
            return doc['ledger_id']
    except (OSError, UnicodeError, ValueError):
        pass
    raise Fault('ledger_unavailable', '本地账本版本标记异常；不会重新建立或取数。')


def assert_live_batch(state: Path) -> None:
    """Reject legacy or incomplete batch state before a live connection; no writes."""
    try:
        _inspect_batch(Path(state))
    except OSError:
        raise Fault('ledger_unavailable', '无法检查本地批次账本；未取数。') from None


def _new_marker(state: Path) -> str:
    # Persist the marker first: an interrupted create must not look like a
    # never-started batch on the next invocation. Do not repair it automatically.
    ledger_id = uid('ledger')
    fd = os.open(state / MARKER_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        stream.write(pack({'schema': LEDGER_SCHEMA, 'ledger_id': ledger_id}) + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return ledger_id


@contextmanager
def _ledger_lease(state: Path):
    state.mkdir(mode=0o700, parents=False, exist_ok=True)
    _private_state(state, required=True)
    path = state / 'portrait-queries.lock'
    private_file(path)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        stat_result = os.fstat(fd)
        private_file(path, required=True)
        if not os.path.samestat(stat_result, path.lstat()):
            raise Fault('ledger_unavailable', '本地账本锁发生变化；未取数。')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Fault('already_running', '本批账本正在使用；请稍后续办同一批次。') from None
        yield
    finally:
        os.close(fd)


class QueryProvider:
    """A serialized, bounded bridge from the local worker to one MCP session."""

    def __init__(self, client):
        self._client = client
        self._loop = asyncio.get_running_loop()
        self._serial = asyncio.Lock()
        self._guard = threading.Lock()
        self._pending = set()
        self._closed = False
        self._timeout = client.settings.timeout_seconds

    async def _call(self, tool_name: str, params: dict):
        async with self._serial:
            with self._guard:
                if self._closed:
                    raise _billing_unknown()
            return await self._client.call(tool_name, params)

    def fetch(self, product_id: str, params: dict) -> dict:
        tool_name = ROUTES.get(product_id, {}).get('tool_name')
        if not isinstance(tool_name, str) or not tool_name.startswith('portrait_query_'):
            raise Fault('invalid_argument', '该产品没有对应的固定查询工具。', billing_confirmed=True)
        started = time.monotonic()
        with self._guard:
            if self._closed:
                # The caller has durably marked inflight; err on the safe side.
                raise _billing_unknown({
                    'error_code': 'billing_unknown',
                    'error_type': 'ProviderClosed',
                    'duration_ms': 0,
                    'billing_confirmed': False,
                })
            query = self._call(tool_name, params)
            try:
                pending = asyncio.run_coroutine_threadsafe(query, self._loop)
            except RuntimeError:
                query.close()
                raise _billing_unknown({
                    'error_code': 'billing_unknown',
                    'error_type': 'LoopClosed',
                    'duration_ms': 0,
                    'billing_confirmed': False,
                }) from None
            self._pending.add(pending)
        try:
            result = pending.result(timeout=self._timeout + 1)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            if not isinstance(result, dict) or set(result) != {'data'} or not isinstance(result['data'], dict):
                rtype, rbytes = _response_summary(result)
                raise Fault(
                    'invalid_response',
                    'MCP 已返回响应但结构不符合 {data: 对象} 契约（非计费未知），未按空结果处理。',
                    billing_confirmed=True,
                    diagnostics={
                        'error_code': 'invalid_response',
                        'error_type': 'ContractShapeError',
                        'response_type': rtype,
                        'response_bytes': rbytes,
                        'duration_ms': elapsed_ms,
                        'billing_confirmed': True,
                    },
                )
            try:
                pack(result['data'])  # Reject non-JSON values including NaN/Infinity.
            except (TypeError, ValueError) as pack_exc:
                rtype, rbytes = _response_summary(result['data'])
                raise Fault(
                    'invalid_response',
                    'MCP 已返回响应但包含非 JSON 数值（如 NaN/Infinity，非计费未知），未按空结果处理。',
                    billing_confirmed=True,
                    diagnostics={
                        'error_code': 'invalid_response',
                        'error_type': type(pack_exc).__name__,
                        'response_type': rtype,
                        'response_bytes': rbytes,
                        'duration_ms': elapsed_ms,
                        'billing_confirmed': True,
                    },
                ) from None
            return result['data']
        except Fault:
            raise
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            code = getattr(exc, 'code', None)
            if isinstance(code, str) and code in _QUERY_FAULTS:
                mapped_code, mapped_msg = _QUERY_FAULTS[code]
                raise Fault(
                    mapped_code,
                    mapped_msg,
                    billing_confirmed=True,
                    diagnostics={
                        'error_code': mapped_code,
                        'error_type': type(exc).__name__,
                        'duration_ms': elapsed_ms,
                        'billing_confirmed': True,
                    },
                ) from None
            pending.cancel()
            raise _billing_unknown({
                'error_code': 'billing_unknown',
                'error_type': type(exc).__name__,
                'duration_ms': elapsed_ms,
                'billing_confirmed': False,
            }) from None
        finally:
            with self._guard:
                self._pending.discard(pending)

    def stop(self):
        with self._guard:
            self._closed = True
            pending = tuple(self._pending)
        for future in pending:
            future.cancel()


class Task:
    """Local roster/plan/result methods; only execute_plan can start collection."""

    def __init__(self, client, backend: str, store: Store, provider: QueryProvider):
        self.settings = client.settings
        self._backend = backend
        self._store = store
        self._tenant = store.settings.tenant
        self._planner = Planner(store)
        self._engine = Engine(store, provider)
        self._execute_lock = threading.Lock()

    def backend_identity(self):
        return self._backend

    async def _local(self, method, args, **kwargs):
        try:
            return await asyncio.to_thread(method, self._tenant, args, **kwargs)
        except (OSError, sqlite3.Error):
            raise Fault('ledger_unavailable', '无法读取或保存本地账本，未自动重试。') from None

    async def stage_roster(self, args):
        return await self._local(self._planner.stage, args)

    async def plan(self, operation, args):
        planner = {'base': self._planner.base, 'resolution': self._planner.resolve, 'topics': self._planner.topics}
        if operation not in planner:
            raise Fault('invalid_argument', '不支持的本地计划类型。')
        return await self._local(planner[operation], args)

    def _execute(self, tenant, args, **kwargs):
        # Keep the lock through the local transaction even if its asyncio
        # waiter is cancelled; another coroutine must not race the worker claim.
        with self._execute_lock:
            return self._engine.execute(tenant, args, **kwargs)

    async def execute_plan(self, args, *, resume_only=False, expected_run_id=None):
        return await self._local(self._execute, args, resume_only=resume_only, expected_run_id=expected_run_id)

    async def get_run(self, args):
        return await self._local(self._engine.get, args)

    async def read_page(self, args):
        return await self._local(self._store.get_page, args)


@asynccontextmanager
async def open_task(client, state: Path, *, live: bool):
    """Open a new/known local batch after verifying the live query contract."""
    if live is not True:
        raise Fault('upstream_unavailable', '本次未启用 --live；不会创建或恢复查询任务。')
    state = Path(state).absolute()
    assert_live_batch(state)
    await client.verify_tools()
    backend = client.backend_identity()
    if not isinstance(backend, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', backend):
        raise Fault('ledger_context_mismatch', '无法验证数据 MCP 连接配置；未取数。')
    try:
        with _ledger_lease(state):
            ledger_id = _inspect_batch(state)
            fresh = ledger_id is None
            if fresh:
                ledger_id = _new_marker(state)
            binding = digest([LEDGER_SCHEMA, ledger_id, backend, CATALOG_DIGEST])
            store = Store(Settings(state / DATABASE_NAME, live=True), binding=binding, fresh=fresh)
            provider = QueryProvider(client)
            task = Task(client, backend, store, provider)
            try:
                yield task
            finally:
                provider.stop()
                # Worker teardown may wait on the MCP event loop: join off it.
                await asyncio.to_thread(task._engine.close)
    except (OSError, sqlite3.Error):
        raise Fault('ledger_unavailable', '无法校验或打开本地账本；未自动重试。') from None
