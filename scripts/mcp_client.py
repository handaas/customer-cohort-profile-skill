#!/usr/bin/env python3
"""MCP client for the customer cohort profile skill.

One context manager owns one MCP session::

    async with mcp_client.connect() as client:
        await client.verify_tools()
        result = await client.call(
            "portrait_query_enterprise_base",
            {"matchKeyword": "企业全称", "keywordType": "name"},
        )

Transport selection:

* ``CUSTOMER_COHORT_PROFILE_MCP_URL`` + ``CUSTOMER_COHORT_PROFILE_MCP_TOKEN``
  use streamable HTTP.  The token is sent only as an ``Authorization`` header.
* Otherwise the target server is launched over stdio through the local
  ``scripts/mcp_server_wrapper.py`` helper.  The helper reads its credential
  bundle inside the server subprocess; this skill never opens ``.env`` files.
  ``HANDAAS_UNIFIED_ENV`` is forwarded as an explicit file name when set,
  otherwise the wrapper keeps its local registry fallback.

No tool arguments, raw records, tokens or credential contents are printed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
import threading
import time
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, AsyncIterator, Mapping, Sequence
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import ROUTES, SkillError, digest  # noqa: E402

SERVER_DIR = "customer-cohort-profile-mcp-server"
WRAPPER_PATH = HERE / "mcp_server_wrapper.py"
DEFAULT_CONFIG_PATH = HERE.parent / "assets" / "config.json"

QUERY_CONTRACT = "v1"
TOOL_PRODUCTS = {
    route["tool_name"]: product_id for product_id, route in ROUTES.items()
    if isinstance(route.get("tool_name"), str)
}
EXPECTED_TOOLS = tuple(TOOL_PRODUCTS)
if len(EXPECTED_TOOLS) != len(ROUTES) or not all(
    re.fullmatch(r"portrait_query_[a-z0-9_]+", name) for name in EXPECTED_TOOLS
):
    raise RuntimeError("本地画像目录缺少唯一的查询工具映射。")

_TRANSPORTS = ("auto", "http", "stdio")
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_PLACEHOLDER_MARKERS = (
    "your_",
    "example",
    "placeholder",
    "changeme",
    "change_me",
    "<",
    ">",
    "...",
    "absolute/path",
    "/path/to/",
    "${",
)


class ConfigError(SkillError):
    """Configuration problem with a safe, printable message."""

    code = "configuration_error"


class MCPError(SkillError):
    """Business or transport failure from an MCP tool call."""

    def __init__(self, code: str, message: str, *, retryable: bool = False):
        self.code = code or "tool_error"
        self.retryable = bool(retryable)
        super().__init__(message)


@dataclass(frozen=True)
class ConnectionSettings:
    transport: str
    http_url: str | None = None
    http_token: str | None = None
    timeout_seconds: float = 60.0
    connect_timeout_seconds: float = 20.0
    server_path: Path | None = None
    server_root: Path | None = None
    repo_root: Path | None = None
    server_python: str | None = None
    wrapper_path: Path | None = None
    unified_env: Path | None = None
    integrator_id: str | None = None
    poll_interval_seconds: float = 1.0
    poll_timeout_seconds: float = 900.0
    config_path: Path | None = None

    def safe_info(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "mode": self.transport,
            "timeout_seconds": self.timeout_seconds,
            "connect_timeout_seconds": self.connect_timeout_seconds,
            "config_file": str(self.config_path) if self.config_path else None,
        }
        if self.transport == "http":
            info.update(
                url=self.http_url,
                token_configured=bool(self.http_token),
            )
        else:
            info.update(
                server_path=str(self.server_path) if self.server_path else None,
                server_root=str(self.server_root) if self.server_root else None,
                repo_root=str(self.repo_root) if self.repo_root else None,
                server_python=self.server_python,
                wrapper_path=str(self.wrapper_path) if self.wrapper_path else None,
                unified_env=str(self.unified_env) if self.unified_env else None,
                integrator_id=self.integrator_id,
            )
        return info

    def backend_identity(self) -> str:
        """Fingerprint the configured connection, not the server's upstream account.

        A different endpoint/token or stdio configuration cannot resume this
        ledger. In-place changes to the backend's upstream credentials are
        deployment changes, not detectable from this connection alone.
        """
        if self.transport == "http":
            payload: dict[str, Any] = {
                "mode": "http",
                "url": self.http_url,
                "token": digest({"token": self.http_token or ""}),
            }
        else:
            payload = {
                "mode": "stdio",
                "server_path": str(self.server_path) if self.server_path else None,
                "server_python": self.server_python,
                "wrapper_path": str(self.wrapper_path) if self.wrapper_path else None,
                "repo_root": str(self.repo_root) if self.repo_root else None,
                "unified_env": str(self.unified_env) if self.unified_env else None,
                "integrator_id": self.integrator_id,
            }
        return digest(payload)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------



def _make_sse_safe_http_client(httpx_mod: Any, **kwargs: Any) -> Any:
    """Create an httpx.AsyncClient whose SSE aiter_lines splits ONLY on CR/LF (immune to U+2028/U+2029)."""
    class _SseSafeAsyncClient(httpx_mod.AsyncClient):
        async def send(self, request: Any, *args: Any, **send_kwargs: Any) -> Any:
            resp = await super().send(request, *args, **send_kwargs)
            ctype = (resp.headers.get("content-type") or "").lower()
            if "text/event-stream" in ctype:
                orig_aiter_text = resp.aiter_text

                async def _safe_aiter_lines():
                    buf = ""
                    async for chunk in orig_aiter_text():
                        buf += chunk
                        start = 0
                        i = 0
                        n = len(buf)
                        while i < n:
                            ch = buf[i]
                            if ch == "\n":
                                yield buf[start:i]
                                i += 1
                                start = i
                            elif ch == "\r":
                                if i + 1 < n:
                                    yield buf[start:i]
                                    i += 2 if buf[i + 1] == "\n" else 1
                                    start = i
                                else:
                                    break
                            else:
                                i += 1
                        buf = buf[start:]
                    if buf:
                        yield buf.rstrip("\r")

                resp.aiter_lines = _safe_aiter_lines  # type: ignore[assignment]
            return resp

    return _SseSafeAsyncClient(**kwargs)


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _is_placeholder(value: str) -> bool:
    text = (value or "").strip()
    if not text:
        return True
    lowered = text.lower()
    if lowered in {"todo", "xxx", "null", "none", "-"}:
        return True
    return any(marker in lowered for marker in _PLACEHOLDER_MARKERS)


def _read_config_input(config: Any) -> tuple[dict[str, Any], Path | None]:
    """Return config mapping plus optional path; never opens dotenv files."""
    if isinstance(config, ConnectionSettings):
        return {}, None
    if isinstance(config, Mapping):
        if not all(isinstance(key, str) for key in config):
            raise ConfigError("配置对象必须使用字符串键。")
        return dict(config), None
    if config is not None:
        path = Path(config).expanduser()
    else:
        explicit = _env("CUSTOMER_COHORT_PROFILE_CONFIG")
        path = Path(explicit).expanduser() if explicit else DEFAULT_CONFIG_PATH
    if not path.exists():
        if config is not None or _env("CUSTOMER_COHORT_PROFILE_CONFIG"):
            raise ConfigError("找不到指定的配置文件；请检查路径。")
        return {}, None
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ConfigError("找不到指定的配置文件；请检查路径。") from None
    except (OSError, UnicodeError):
        raise ConfigError("不能读取配置文件；请检查权限及编码。") from None
    except ValueError:
        raise ConfigError("配置文件不是合法 JSON；请检查语法。") from None
    if not isinstance(payload, dict):
        raise ConfigError("配置文件顶层必须是 JSON 对象。")
    return payload, path


def _number(raw: Any, field: str, default: float, minimum: float, maximum: float,
            errors: list[str], warnings: list[str], *, allow_empty: bool = True) -> float:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        if allow_empty:
            return default
        errors.append(f"{field} 不能为空。")
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        errors.append(f"{field} 必须是数字。")
        return default
    if not minimum <= value <= maximum:
        errors.append(f"{field} 必须在 {minimum:g} 到 {maximum:g} 之间。")
        return default
    return value


def _clean_path(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _path_setting(value: str) -> Path:
    path = Path(value).expanduser()
    try:
        return path.resolve()
    except OSError:
        return path


def _candidate_server_paths(roots: list[Path]) -> list[Path]:
    candidates: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            resolved = path.expanduser()
        if resolved not in seen:
            seen.add(resolved)
            candidates.append(resolved)

    for root in roots:
        add(root / SERVER_DIR / "server" / "mcp_server.py")
        add(root / "server" / "mcp_server.py")
    home = Path.home()
    for root in (
        HERE.parents[2].parent / "handaas-mcp-server",
        HERE.parents[2] / "handaas-mcp-server",
        Path.cwd(),
        Path.cwd().parent,
        home / "Project" / "handaas-mcp-server",
    ):
        add(root / SERVER_DIR / "server" / "mcp_server.py")
        if root.name == SERVER_DIR:
            add(root / "server" / "mcp_server.py")
    return candidates


def _resolve_server_path(explicit: str, root_value: str) -> Path | None:
    if explicit:
        candidate = _path_setting(explicit)
        return candidate if candidate.is_file() else None
    roots: list[Path] = []
    if root_value:
        roots.append(_path_setting(root_value))
    for candidate in _candidate_server_paths(roots):
        if candidate.is_file():
            return candidate
    return None


def _server_root_for(server_path: Path) -> Path:
    parent = server_path.parent
    return parent.parent if parent.name == "server" else parent


def _which_or_path(value: str) -> tuple[str | None, bool]:
    # Do not call Path.resolve()/realpath here: venv/bin/python is a symlink to
    # the base interpreter, and resolving it would bypass pyvenv.cfg.
    candidate = Path(os.path.abspath(os.path.expanduser(value)))
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate), True
    found = shutil.which(value)
    if found:
        absolute = os.path.abspath(found)
        if os.path.isfile(absolute) and os.access(absolute, os.X_OK):
            return absolute, True
    return value, False


def _resolve_python(explicit: str, server_root: Path | None) -> str:
    if explicit:
        candidate = Path(explicit).expanduser()
        if not candidate.is_absolute() and server_root is not None:
            for base in (server_root, server_root.parent, Path.cwd()):
                trial = base / candidate
                if trial.is_file() and os.access(trial, os.X_OK):
                    return str(trial.absolute())
        return _which_or_path(explicit)[0] or explicit
    if server_root is not None:
        for candidate in (
            server_root / "mcp_env" / "bin" / "python",
            server_root / ".venv" / "bin" / "python",
        ):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                # Keep the venv path/symlink; resolving it would lose the venv.
                return str(candidate.absolute())
    return sys.executable


def _validate_http_url(url: str, *, allow_insecure: bool) -> str:
    text = url.strip()
    if not text:
        raise ConfigError("HTTP 模式需要 CUSTOMER_COHORT_PROFILE_MCP_URL。")
    if any(ch in text for ch in "\r\n\t "):
        raise ConfigError("MCP URL 不能包含空白字符。")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise ConfigError("MCP URL 格式无效。") from None
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ConfigError("MCP URL 必须是 http(s) 绝对地址。")
    if parts.username or parts.password:
        raise ConfigError("MCP URL 不能包含用户名或密码。")
    if parts.query or parts.fragment:
        raise ConfigError("MCP URL 不能包含查询串或片段；访问令牌只放在请求头。")
    host = parts.hostname.lower()
    if parts.scheme == "http" and host not in _LOOPBACK_HOSTS and not allow_insecure:
        raise ConfigError("非本机 MCP 地址必须使用 HTTPS；如确需内网明文请显式设置 allow_insecure_http。")
    path = parts.path or "/mcp"
    if path == "/":
        path = "/mcp"
    host_text = f"[{host}]" if ":" in host and not host.startswith("[") else host
    netloc = host_text + (f":{port}" if port else "")
    return f"{parts.scheme}://{netloc}{path}"


def _config_section(raw: Mapping[str, Any], key: str) -> dict[str, Any]:
    section = raw.get(key)
    return section if isinstance(section, dict) else {}


def _resolve_settings(config: Any = None, *, allow_placeholders: bool = False) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    if isinstance(config, ConnectionSettings):
        return {"ok": True, "errors": [], "warnings": [], "settings": config}

    raw, config_path = _read_config_input(config)
    http_cfg = _config_section(raw, "http")
    stdio_cfg = _config_section(raw, "stdio")
    poll_cfg = _config_section(raw, "poll")

    transport = (_env("CUSTOMER_COHORT_PROFILE_MCP_TRANSPORT")
                 or str(raw.get("transport") or "auto")).strip().lower()
    if transport not in _TRANSPORTS:
        errors.append("transport 必须是 auto、http 或 stdio。")
        transport = "auto"

    url = (_env("CUSTOMER_COHORT_PROFILE_MCP_URL")
           or _clean_path(http_cfg.get("url"))).strip()
    token = (_env("CUSTOMER_COHORT_PROFILE_MCP_TOKEN")
             or _clean_path(http_cfg.get("token")))
    if token and not all(33 <= ord(ch) <= 126 for ch in token):
        errors.append("访问令牌只能包含可打印 ASCII 字符。")
    if token and len(token) < 32:
        warnings.append("访问令牌短于 32 个字符，服务端通常会拒绝。")

    timeout = _number(
        _env("CUSTOMER_COHORT_PROFILE_MCP_TIMEOUT") or http_cfg.get("timeout_seconds"),
        "timeout_seconds", 60.0, 1.0, 3600.0, errors, warnings,
    )
    connect_timeout = _number(
        _env("CUSTOMER_COHORT_PROFILE_MCP_CONNECT_TIMEOUT")
        or http_cfg.get("connect_timeout_seconds"),
        "connect_timeout_seconds", 20.0, 1.0, 600.0, errors, warnings,
    )
    allow_insecure = bool(http_cfg.get("allow_insecure_http", False))

    url_placeholder = bool(url) and _is_placeholder(url)
    token_placeholder = bool(token) and _is_placeholder(token)
    if url_placeholder:
        if allow_placeholders:
            warnings.append("HTTP URL 仍是占位值，已跳过 HTTP 校验。")
            url = ""
        else:
            errors.append("HTTP URL 仍是占位值。")
    if token_placeholder:
        if allow_placeholders:
            warnings.append("HTTP 访问令牌仍是占位值，已跳过 HTTP 校验。")
            token = ""
        else:
            errors.append("HTTP 访问令牌仍是占位值。")

    chosen_http = transport == "http" or (transport == "auto" and bool(url))
    safe_url: str | None = None
    if chosen_http:
        if url:
            try:
                safe_url = _validate_http_url(url, allow_insecure=allow_insecure)
            except ConfigError as exc:
                errors.append(str(exc))
        else:
            errors.append("HTTP 模式必须配置 CUSTOMER_COHORT_PROFILE_MCP_URL。")
        if not token:
            errors.append("HTTP 模式必须配置 CUSTOMER_COHORT_PROFILE_MCP_TOKEN。")

    server_path: Path | None = None
    server_root: Path | None = None
    repo_root: Path | None = None
    server_python: str | None = None
    wrapper_path: Path | None = None
    unified_env: Path | None = None
    integrator_id: str | None = None

    if not chosen_http:
        explicit_server = (_env("CUSTOMER_COHORT_PROFILE_MCP_SERVER_PATH")
                           or _clean_path(stdio_cfg.get("server_path")))
        root_value = (_env("HANDAAS_MCP_SERVER_ROOT")
                      or _clean_path(stdio_cfg.get("server_root")))
        if explicit_server and _is_placeholder(explicit_server):
            if allow_placeholders:
                warnings.append("本地 MCP server 路径仍是占位值。")
                explicit_server = ""
            else:
                errors.append("本地 MCP server 路径仍是占位值。")
        server_path = _resolve_server_path(explicit_server, root_value)
        if server_path is None:
            message = ("未找到本地 MCP server（customer-cohort-profile-mcp-server/server/mcp_server.py）；"
                       "请设置 CUSTOMER_COHORT_PROFILE_MCP_SERVER_PATH 或 HANDAAS_MCP_SERVER_ROOT。")
            if allow_placeholders:
                warnings.append(message)
            else:
                errors.append(message)
        else:
            server_root = _server_root_for(server_path)
            if root_value:
                try:
                    candidate_root = _path_setting(root_value)
                except OSError:
                    candidate_root = None
                if candidate_root is not None and candidate_root.is_dir():
                    repo_root = candidate_root
            if repo_root is None:
                repo_root = server_root.parent

        explicit_python = (_env("CUSTOMER_COHORT_PROFILE_MCP_PYTHON")
                           or _env("HANDAAS_MCP_PYTHON")
                           or _clean_path(stdio_cfg.get("python")))
        if explicit_python and _is_placeholder(explicit_python):
            if allow_placeholders:
                warnings.append("服务端解释器路径仍是占位值。")
                explicit_python = ""
            else:
                errors.append("服务端解释器路径仍是占位值。")
        server_python = _resolve_python(explicit_python, server_root)
        if explicit_python:
            exists = Path(server_python).expanduser().is_file() or bool(
                shutil.which(server_python)
            )
            if not exists:
                message = "服务端解释器不存在或不可执行。"
                if allow_placeholders:
                    warnings.append(message)
                else:
                    errors.append(message)

        wrapper_value = (_env("CUSTOMER_COHORT_PROFILE_MCP_WRAPPER")
                         or _clean_path(stdio_cfg.get("wrapper_path")))
        wrapper_path = _path_setting(wrapper_value) if wrapper_value else WRAPPER_PATH
        if not wrapper_path.is_file():
            message = "未找到 scripts/mcp_server_wrapper.py，本地 stdio 无法启动。"
            if allow_placeholders:
                warnings.append(message)
            else:
                errors.append(message)

        unified_value = (_env("HANDAAS_UNIFIED_ENV")
                         or _clean_path(stdio_cfg.get("unified_env")))
        if unified_value:
            if _is_placeholder(unified_value):
                if allow_placeholders:
                    warnings.append("HANDAAS_UNIFIED_ENV 仍是占位值。")
                    unified_value = ""
                else:
                    errors.append("HANDAAS_UNIFIED_ENV 仍是占位值。")
            if unified_value:
                unified_env = _path_setting(unified_value)
                if not unified_env.is_file():
                    message = "HANDAAS_UNIFIED_ENV 指向的文件不存在。"
                    if allow_placeholders:
                        warnings.append(message)
                    else:
                        errors.append(message)

        integrator_value = (_env("HANDAAS_INTEGRATOR_ID")
                            or _clean_path(stdio_cfg.get("integrator_id")))
        if integrator_value:
            if not re.fullmatch(r"[0-9a-fA-F]{24}", integrator_value):
                errors.append("HANDAAS_INTEGRATOR_ID 必须是 24 位十六进制 ID。")
            else:
                integrator_id = integrator_value

        if root_value:
            try:
                root_path = _path_setting(root_value)
                if not root_path.is_dir():
                    warnings.append("HANDAAS_MCP_SERVER_ROOT 不是存在的目录。")
            except OSError:
                warnings.append("HANDAAS_MCP_SERVER_ROOT 路径无效。")

    poll_interval = _number(
        _env("CUSTOMER_COHORT_PROFILE_POLL_INTERVAL_SECONDS")
        or poll_cfg.get("interval_seconds"),
        "poll.interval_seconds", 1.0, 0.0, 300.0, errors, warnings,
    )
    poll_timeout = _number(
        _env("CUSTOMER_COHORT_PROFILE_POLL_TIMEOUT_SECONDS")
        or poll_cfg.get("timeout_seconds"),
        "poll.timeout_seconds", 900.0, 1.0, 86400.0, errors, warnings,
    )

    ok = not errors
    settings = None
    if ok:
        settings = ConnectionSettings(
            transport="http" if chosen_http else "stdio",
            http_url=safe_url,
            http_token=token or None,
            timeout_seconds=timeout,
            connect_timeout_seconds=connect_timeout,
            server_path=server_path,
            server_root=server_root,
            repo_root=repo_root,
            server_python=server_python,
            wrapper_path=wrapper_path,
            unified_env=unified_env,
            integrator_id=integrator_id,
            poll_interval_seconds=poll_interval,
            poll_timeout_seconds=poll_timeout,
            config_path=config_path,
        )
    return {
        "ok": ok,
        "errors": errors,
        "warnings": warnings,
        "settings": settings,
        "connectable": bool(
            settings
            and (
                (settings.transport == "http" and settings.http_url)
                or (settings.transport == "stdio" and settings.server_path and settings.wrapper_path)
            )
        ),
    }


def load_settings(config: Any = None, *, allow_placeholders: bool = False) -> ConnectionSettings:
    """Resolve configuration strictly; errors never echo secrets."""
    resolved = _resolve_settings(config, allow_placeholders=allow_placeholders)
    if not resolved["ok"] or resolved["settings"] is None:
        message = "；".join(resolved["errors"]) or "MCP 连接配置无效。"
        raise ConfigError(message[:500])
    return resolved["settings"]


def inspect_config(config: Any = None, *, allow_placeholders: bool = False) -> dict[str, Any]:
    """Safe, printable configuration summary for validate_config.py."""
    try:
        resolved = _resolve_settings(config, allow_placeholders=allow_placeholders)
    except SkillError as exc:
        return {"ok": False, "errors": [str(exc)], "warnings": [], "config": {}, "connectable": False}
    except Exception:
        return {
            "ok": False,
            "errors": ["解析 MCP 配置时发生未预期错误；未输出任何凭证。"],
            "warnings": [],
            "config": {},
            "connectable": False,
        }
    settings = resolved.get("settings")
    return {
        "ok": bool(resolved["ok"]),
        "errors": list(resolved["errors"]),
        "warnings": list(resolved["warnings"]),
        "connectable": bool(resolved.get("connectable")),
        "config": settings.safe_info() if settings else {},
    }


def resolve_local_server_path(config: Any = None) -> Path | None:
    settings = load_settings(config)
    return settings.server_path


# ---------------------------------------------------------------------------
# MCP result handling
# ---------------------------------------------------------------------------


def _plain(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        try:
            return value.model_dump(mode="json", by_alias=True)
        except TypeError:
            return value.model_dump()
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def unwrap_public_error(exc: BaseException) -> SkillError | None:
    """Find a public SkillError inside an ExceptionGroup/cause chain.

    Task-group and transport libraries may wrap the real safe business error in
    one or more exception groups.  Callers should surface that error instead of
    an implementation traceback.  Unknown exceptions return ``None`` so the
    caller can emit a fixed safe message.
    """
    seen: set[int] = set()

    def walk(item: BaseException) -> SkillError | None:
        if isinstance(item, SkillError):
            return item
        marker = id(item)
        if marker in seen:
            return None
        seen.add(marker)
        children = getattr(item, "exceptions", None)
        if isinstance(children, (list, tuple)):
            for child in children:
                if isinstance(child, BaseException):
                    found = walk(child)
                    if found is not None:
                        return found
        for attr in ("__cause__", "__context__"):
            child = getattr(item, attr, None)
            if isinstance(child, BaseException) and child is not item:
                found = walk(child)
                if found is not None:
                    return found
        return None

    return walk(exc)


def _text_items(value: Mapping[str, Any]) -> list[str]:
    content = value.get("content")
    if not isinstance(content, list):
        return []
    texts: list[str] = []
    for item in content:
        item = _plain(item)
        if isinstance(item, dict) and item.get("type") == "text":
            text = item.get("text")
            if isinstance(text, str):
                texts.append(text)
    return texts


def _parse_text_payload(value: Mapping[str, Any]) -> Any:
    text = "\n".join(_text_items(value)).strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


# Never echo arbitrary error codes/messages or honor retry hints from a remote.
_QUERY_ERRORS = {
    "invalid_argument": "参数不符合查询约束；本次未查询。",
    "invalid_arguments": "参数不符合查询约束；本次未查询。",
    "unknown_tool": "目标查询工具不存在。",
    "live_disabled": "查询端未启用真实上游；本次未查询。",
    "configuration_error": "查询端配置不完整；请检查服务部署。",
    "upstream_unavailable": "上游未接通或拒绝服务；本次未取得结果。",
    "upstream_denied": "上游拒绝访问；请检查产品订阅与权限。",
    "upstream_rejected": "上游拒绝了本次查询。",
    "upstream_schema_error": "上游已返回响应但业务数据结构不符合契约（非计费未知）；未按空结果处理。",
    "invalid_response": "MCP 已返回响应但格式不符合契约（非计费未知）；未按空结果处理。",
    "internal_error": "查询端发生内部错误且结果未能确认；不得自动重发。",
    "billing_unknown": "查询结果或计费状态未能确认；不得自动重发。",
}


def _raise_remote_error(payload: Any) -> None:
    code = payload.get("code") if isinstance(payload, dict) else None
    if isinstance(code, str) and code in _QUERY_ERRORS:
        raise MCPError(code, _QUERY_ERRORS[code])
    raise MCPError("tool_error", "MCP 查询失败且结果未能确认；不得自动重发。")


def _extract_result(value: Any) -> dict[str, Any]:
    plain = _plain(value)
    if not isinstance(plain, dict):
        raise MCPError("invalid_response", "MCP 返回格式异常；未按空结果处理。")
    is_error = plain.get("isError", plain.get("is_error", False))
    structured = plain.get("structuredContent", plain.get("structured_content"))
    payload = structured if structured is not None else _parse_text_payload(plain)
    if is_error is True:
        _raise_remote_error(payload)
    if (is_error is not False or not isinstance(payload, dict)
            or set(payload) != {"data"} or not isinstance(payload["data"], dict)):
        raise MCPError("invalid_response", "MCP 成功结果必须为 {data: 对象}；未按空结果处理。")
    try:
        json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        raise MCPError("invalid_response", "MCP 成功结果包含不可用的数据；未按空结果处理。") from None
    return payload


def _extract_http_status(exc: BaseException) -> int | None:
    """Walk ExceptionGroup/cause chains to locate an HTTP status code safely."""
    seen: set[int] = set()

    def walk(item: BaseException) -> int | None:
        marker = id(item)
        if marker in seen:
            return None
        seen.add(marker)
        response = getattr(item, "response", None)
        status = getattr(response, "status_code", None)
        if isinstance(status, int):
            return status
        children = getattr(item, "exceptions", None)
        if isinstance(children, (list, tuple)):
            for child in children:
                if isinstance(child, BaseException):
                    found = walk(child)
                    if found is not None:
                        return found
        for attr in ("__cause__", "__context__"):
            child = getattr(item, attr, None)
            if isinstance(child, BaseException) and child is not item:
                found = walk(child)
                if found is not None:
                    return found
        return None

    return walk(exc)


def _safe_transport_message(exc: BaseException, settings: ConnectionSettings) -> str:
    status = _extract_http_status(exc)
    if isinstance(status, int):
        if status == 401:
            return "MCP HTTP 认证失败（401）；请检查访问令牌与端点配置。"
        if status == 403:
            return "MCP HTTP 访问被拒绝（403）；请检查端点权限。"
        if status >= 500:
            return f"MCP HTTP 服务暂时不可用（{status}）。"
        return f"MCP HTTP 请求失败（{status}）。"
    if settings.transport == "stdio":
        return "无法启动或连接本地 MCP 服务；请检查服务解释器、wrapper 与凭证配置。"
    return "无法建立 MCP HTTP 会话；请检查端点、网络与访问令牌。"


# ---------------------------------------------------------------------------
# Transports
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _http_streams(settings: ConnectionSettings) -> AsyncIterator[tuple[Any, Any]]:
    try:
        import httpx
    except ImportError:
        raise ConfigError("HTTP MCP 需要安装 mcp>=1.26 与 httpx。") from None
    try:
        from mcp.client.streamable_http import streamable_http_client
        legacy_http = None
    except ImportError:
        try:
            from mcp.client.streamable_http import streamablehttp_client as legacy_http  # type: ignore
        except ImportError:
            raise ConfigError("HTTP MCP 需要安装 mcp>=1.26。") from None
        streamable_http_client = None  # type: ignore
    if not settings.http_url or not settings.http_token:
        raise ConfigError("HTTP MCP 缺少地址或访问令牌。")
    headers = {"Authorization": f"Bearer {settings.http_token}"}
    timeout = httpx.Timeout(
        settings.timeout_seconds,
        connect=min(settings.connect_timeout_seconds, settings.timeout_seconds),
        read=max(settings.timeout_seconds, 300.0),
    )
    async with _make_sse_safe_http_client(httpx, 
        headers=headers,
        timeout=timeout,
        follow_redirects=False,
    ) as http_client:
        if streamable_http_client is not None:
            async with streamable_http_client(settings.http_url, http_client=http_client) as streams:
                yield streams[0], streams[1]
        else:
            async with legacy_http(  # type: ignore[misc]
                settings.http_url,
                headers=headers,
                timeout=settings.timeout_seconds,
                sse_read_timeout=max(settings.timeout_seconds, 300.0),
            ) as streams:
                yield streams[0], streams[1]


@asynccontextmanager
async def _stdio_streams(settings: ConnectionSettings) -> AsyncIterator[tuple[Any, Any]]:
    try:
        from mcp import StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError:
        try:
            from mcp.client.stdio import StdioServerParameters, stdio_client  # type: ignore
        except Exception:
            raise ConfigError("本地 MCP 需要安装 mcp>=1.26。") from None
    except Exception:
        raise ConfigError("本地 MCP 需要安装 mcp>=1.26。") from None
    if not settings.server_path or not settings.wrapper_path or not settings.server_python:
        raise ConfigError("本地 stdio 配置缺少 server 路径、wrapper 或解释器。")
    child_env: dict[str, str] = {}
    if settings.unified_env:
        child_env["HANDAAS_UNIFIED_ENV"] = str(settings.unified_env)
    if settings.integrator_id:
        child_env["HANDAAS_INTEGRATOR_ID"] = settings.integrator_id
    if settings.server_root:
        child_env["HANDAAS_MCP_SERVER_ROOT"] = str(settings.repo_root or settings.server_root)
    if os.environ.get("PORTRAIT_LIVE"):
        child_env["PORTRAIT_LIVE"] = os.environ["PORTRAIT_LIVE"]
    child_env["PYTHONUNBUFFERED"] = "1"
    params = StdioServerParameters(
        command=settings.server_python,
        # The pre-cutover service rejects this option before constructing its
        # engine; waiting for discovery would be too late to prevent recovery.
        args=[str(settings.wrapper_path), str(settings.server_path), "stdio", "--query-contract", QUERY_CONTRACT],
        env=child_env,
        cwd=str(settings.server_root) if settings.server_root else None,
    )
    async with stdio_client(params) as streams:
        read_stream, write_stream = streams[0], streams[1]
        yield read_stream, write_stream


@asynccontextmanager
async def _open_streams(settings: ConnectionSettings) -> AsyncIterator[tuple[Any, Any]]:
    if settings.transport == "http":
        async with _http_streams(settings) as streams:
            yield streams
    elif settings.transport == "stdio":
        async with _stdio_streams(settings) as streams:
            yield streams
    else:
        raise ConfigError("未知 MCP 传输方式。")


# ---------------------------------------------------------------------------
# Per-product rate limiter (default 5 QPS per identical product_id)
# ---------------------------------------------------------------------------

DEFAULT_PRODUCT_QPS = 5.0


def _resolve_product_qps(default: float = DEFAULT_PRODUCT_QPS) -> float:
    raw = os.environ.get("HANDAAS_PRODUCT_QPS")
    if raw is None or not str(raw).strip():
        return default
    try:
        val = float(str(raw).strip())
    except ValueError:
        return default
    if val != val or val == float("inf") or val == float("-inf"):
        return default
    return val


class _AsyncProductRateLimiter:
    """相同 product_id 的异步频率限制器（默认 5 QPS，不同商品互不阻塞）。"""

    def __init__(self, qps: float | None = None) -> None:
        self._fixed_qps = qps
        self._lock = threading.Lock()
        self._next_allowed: dict[str, float] = {}

    def _qps(self) -> float:
        return _resolve_product_qps() if self._fixed_qps is None else self._fixed_qps

    def _reserve_wait(self, product_ids: Sequence[str]) -> float:
        qps = self._qps()
        keys = tuple(dict.fromkeys(pid for pid in product_ids if pid))
        if qps <= 0 or not keys:
            return 0.0
        interval = 1.0 / qps
        with self._lock:
            now = time.monotonic()
            if len(self._next_allowed) > 1024:
                self._next_allowed = {k: v for k, v in self._next_allowed.items() if v > now}
            scheduled = max([now, *(self._next_allowed.get(k, now) for k in keys)])
            next_slot = scheduled + interval
            for k in keys:
                self._next_allowed[k] = next_slot
            return max(0.0, scheduled - now)

    async def acquire(self, *product_ids: str) -> float:
        wait = self._reserve_wait(product_ids)
        if wait > 0:
            await asyncio.sleep(wait)
        return wait

    def reset(self, product_id: str | None = None) -> None:
        with self._lock:
            if product_id is None:
                self._next_allowed.clear()
            else:
                self._next_allowed.pop(product_id, None)


_PRODUCT_RATE_LIMITER = _AsyncProductRateLimiter()


# ---------------------------------------------------------------------------
# Public client
# ---------------------------------------------------------------------------


class MCPClient:
    """A single initialized MCP session; do not call it concurrently."""

    def __init__(self, session: Any, settings: ConnectionSettings):
        self._session = session
        self.settings = settings
        self._tool_definitions: list[dict[str, Any]] | None = None
        self._tool_names: list[str] | None = None
        self._verified = False

    @property
    def transport(self) -> str:
        return self.settings.transport

    def connection_info(self) -> dict[str, Any]:
        return self.settings.safe_info()

    def backend_identity(self) -> str:
        return self.settings.backend_identity()

    async def tool_definitions(self) -> list[dict[str, Any]]:
        if self._tool_definitions is None:
            try:
                result = await asyncio.wait_for(
                    self._session.list_tools(),
                    timeout=self.settings.timeout_seconds,
                )
            except asyncio.TimeoutError:
                raise MCPError("timeout", "获取 MCP 工具清单超时；未自动重试。", retryable=True) from None
            except (asyncio.CancelledError, KeyboardInterrupt, SystemExit, GeneratorExit):
                raise
            except BaseException as exc:
                public = unwrap_public_error(exc)
                if isinstance(public, SkillError):
                    raise public from None
                raise MCPError(
                    "transport_error",
                    _safe_transport_message(exc, self.settings),
                    retryable=True,
                ) from None
            plain = _plain(result)
            tools = plain.get("tools") if isinstance(plain, dict) else None
            if not isinstance(tools, list):
                raise MCPError("invalid_response", "MCP 工具清单格式异常。")
            definitions: list[dict[str, Any]] = []
            names: list[str] = []
            for tool in tools:
                item = _plain(tool)
                name = item.get("name") if isinstance(item, dict) else None
                if not isinstance(name, str) or not name:
                    raise MCPError("invalid_response", "MCP 工具清单包含无效名称。")
                if name in names:
                    raise MCPError("invalid_response", "MCP 工具清单存在重复名称。")
                names.append(name)
                definitions.append(item)
            self._tool_names = names
            self._tool_definitions = definitions
        return [dict(item) for item in self._tool_definitions]

    async def tools(self) -> list[str]:
        """Return the discovered tool names (no upstream query)."""
        if self._tool_names is None:
            await self.tool_definitions()
        return list(self._tool_names or [])

    async def verify_tools(self) -> dict[str, Any]:
        """Bind tool names and advertised fixed product IDs to this query contract."""
        if not self._verified:
            definitions = await self.tool_definitions()
            if {item["name"] for item in definitions} != set(EXPECTED_TOOLS):
                raise MCPError("tool_contract_mismatch", "MCP 查询工具清单与本地目录不匹配；请同步更新两端。")
            for tool in definitions:
                metadata = tool.get("_meta")
                if (not isinstance(metadata, dict)
                        or metadata.get("portrait_query_contract") != QUERY_CONTRACT
                        or metadata.get("portrait_product_id") != TOOL_PRODUCTS[tool["name"]]):
                    raise MCPError("tool_contract_mismatch", "MCP 查询工具的产品绑定或版本不符；未查询。")
            self._verified = True
        return {"ok": True, "tools": await self.tools()}

    async def call(self, name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Call one known tool; errors raise MCPError instead of looking empty."""
        if not isinstance(name, str) or name not in EXPECTED_TOOLS:
            raise MCPError("unknown_tool", "未知 MCP 工具，拒绝发送调用。")
        if arguments is None:
            payload: dict[str, Any] = {}
        elif isinstance(arguments, Mapping):
            payload = dict(arguments)
        else:
            raise MCPError("invalid_arguments", "MCP 工具参数必须是 JSON 对象。")
        if not self._verified:
            await self.verify_tools()
        await _PRODUCT_RATE_LIMITER.acquire(TOOL_PRODUCTS[name])
        try:
            result = await asyncio.wait_for(
                self._session.call_tool(name, payload),
                timeout=self.settings.timeout_seconds,
            )
        except asyncio.TimeoutError:
            raise MCPError("timeout", "MCP 工具调用超时；查询结果未能确认。") from None
        except SkillError:
            raise
        except (asyncio.CancelledError, KeyboardInterrupt, SystemExit, GeneratorExit):
            raise
        except BaseException as exc:
            public = unwrap_public_error(exc)
            if isinstance(public, SkillError):
                raise public from None
            raise MCPError(
                "transport_error",
                _safe_transport_message(exc, self.settings),
            ) from None
        return _extract_result(result)


@asynccontextmanager
async def _connect_settings(settings: ConnectionSettings) -> AsyncIterator[MCPClient]:
    try:
        from mcp import ClientSession
    except Exception:
        raise ConfigError("缺少 MCP SDK；请安装 mcp>=1.26。") from None
    async with AsyncExitStack() as stack:
        try:
            streams = await stack.enter_async_context(_open_streams(settings))
        except (SkillError, asyncio.CancelledError, KeyboardInterrupt, SystemExit, GeneratorExit):
            raise
        except BaseException as exc:
            public = unwrap_public_error(exc)
            if isinstance(public, SkillError):
                raise public from None
            raise ConfigError(_safe_transport_message(exc, settings)) from None
        read_stream, write_stream = streams[0], streams[1]
        try:
            session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
        except (SkillError, asyncio.CancelledError, KeyboardInterrupt, SystemExit, GeneratorExit):
            raise
        except BaseException as exc:
            public = unwrap_public_error(exc)
            if isinstance(public, SkillError):
                raise public from None
            raise ConfigError(_safe_transport_message(exc, settings)) from None
        try:
            await asyncio.wait_for(session.initialize(), timeout=settings.connect_timeout_seconds)
        except asyncio.TimeoutError:
            raise ConfigError("MCP 会话初始化超时；请检查服务状态。") from None
        except (SkillError, asyncio.CancelledError, KeyboardInterrupt, SystemExit, GeneratorExit):
            raise
        except BaseException as exc:
            public = unwrap_public_error(exc)
            if isinstance(public, SkillError):
                raise public from None
            raise ConfigError(_safe_transport_message(exc, settings)) from None
        yield MCPClient(session, settings)


@asynccontextmanager
async def connect(config: Any = None) -> AsyncIterator[MCPClient]:
    """Open exactly one MCP session for all calls in the context."""
    settings = load_settings(config)
    manager = _connect_settings(settings)
    try:
        client = await manager.__aenter__()
    except (SkillError, asyncio.CancelledError, KeyboardInterrupt, SystemExit, GeneratorExit):
        raise
    except BaseException as exc:
        public = unwrap_public_error(exc)
        if isinstance(public, SkillError):
            raise public from None
        status = _extract_http_status(exc)
        if isinstance(status, int):
            raise ConfigError(_safe_transport_message(exc, settings)) from None
        raise ConfigError("MCP 会话初始化失败；请检查服务状态与配置。") from None
    body_error: BaseException | None = None
    try:
        yield client
    except BaseException as exc:
        body_error = exc
        raise
    finally:
        try:
            if body_error is None:
                await manager.__aexit__(None, None, None)
            else:
                await manager.__aexit__(type(body_error), body_error, body_error.__traceback__)
        except (SkillError, asyncio.CancelledError, KeyboardInterrupt, SystemExit, GeneratorExit):
            if body_error is None:
                raise
        except BaseException as exc:
            if body_error is None:
                public = unwrap_public_error(exc)
                if isinstance(public, SkillError):
                    raise public from None
                raise ConfigError("MCP 会话关闭失败；请检查服务状态。") from None


async def ping(config: Any = None, *, timeout_seconds: float | None = None) -> dict[str, Any]:
    """Verify the query contract without dispatching any business query."""
    settings = load_settings(config)
    if timeout_seconds is not None:
        if not 1.0 <= float(timeout_seconds) <= 3600.0:
            raise ConfigError("ping 超时时间必须在 1 到 3600 秒之间。")
        settings = replace(
            settings,
            timeout_seconds=float(timeout_seconds),
            connect_timeout_seconds=min(settings.connect_timeout_seconds, float(timeout_seconds)),
        )
    async with connect(settings) as client:
        verified = await client.verify_tools()
        info = settings.safe_info()
        return {
            "ok": True,
            "transport": info["mode"],
            "tool_count": len(verified["tools"]),
            "tools": verified["tools"],
            "endpoint": info.get("url") or info.get("server_path"),
            "config_file": info.get("config_file"),
        }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_json(payload: Mapping[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Customer cohort profile MCP client.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("ping", "tools"):
        sub = subparsers.add_parser(command)
        sub.add_argument("--config", help="Optional config.json path.")
        sub.add_argument("--timeout", type=float, default=None, help="Timeout in seconds.")
    args = parser.parse_args(argv)
    try:
        if args.command == "ping":
            result = asyncio.run(ping(config=args.config, timeout_seconds=args.timeout))
        else:
            settings = load_settings(args.config)
            async def _tools() -> dict[str, Any]:
                async with connect(settings) as client:
                    names = await client.tools()
                    return {
                        "ok": True,
                        "transport": settings.transport,
                        "tool_count": len(names),
                        "tools": names,
                    }
            result = asyncio.run(_tools())
    except SkillError as exc:
        _print_json({"ok": False, "error": str(exc)})
        return 1
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:
        public = unwrap_public_error(exc)
        message = str(public) if isinstance(public, SkillError) else "MCP 客户端发生未预期错误；请检查服务与配置。"
        _print_json({"ok": False, "error": message})
        return 1
    _print_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
