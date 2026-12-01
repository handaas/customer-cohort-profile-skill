#!/usr/bin/env python3
"""Validate customer cohort profile MCP connection settings without secrets.

Static validation never opens a socket and never reads ``.env`` contents.
``--ping`` additionally opens one MCP session, lists tools and verifies the
44 fixed-product ``portrait_query_*`` contract; it does not call a business
tool or dispatch an upstream query.

Examples::

    python scripts/validate_config.py
    python scripts/validate_config.py --config assets/config.example.json --allow-placeholders
    python scripts/validate_config.py --ping
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import SkillError  # noqa: E402
import mcp_client  # noqa: E402


def validate(config: Any = None, *, allow_placeholders: bool = False) -> dict[str, Any]:
    try:
        inspection = mcp_client.inspect_config(
            config,
            allow_placeholders=allow_placeholders,
        )
    except SkillError as exc:
        return {
            "ok": False,
            "errors": [str(exc)],
            "warnings": [],
            "connectable": False,
            "config": {},
        }
    except Exception:
        return {
            "ok": False,
            "errors": ["读取 MCP 配置时发生未预期错误；未输出任何凭证。"],
            "warnings": [],
            "connectable": False,
            "config": {},
        }
    return {
        "ok": bool(inspection.get("ok")),
        "errors": list(inspection.get("errors") or []),
        "warnings": list(inspection.get("warnings") or []),
        "connectable": bool(inspection.get("connectable")),
        "config": inspection.get("config") or {},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate customer cohort profile MCP configuration (no secrets printed)."
    )
    parser.add_argument("--config", help="Optional config.json path.")
    parser.add_argument(
        "--allow-placeholders",
        action="store_true",
        help="Treat example/placeholder values as warnings (syntax smoke check).",
    )
    parser.add_argument(
        "--ping",
        action="store_true",
        help="Open one MCP session and verify the 44 expected query tools.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Ping timeout in seconds.",
    )
    args = parser.parse_args(argv)

    result = validate(args.config, allow_placeholders=args.allow_placeholders)
    if args.ping:
        if not result["ok"] or not result["connectable"]:
            result["ping"] = {
                "ok": False,
                "error": "配置不完整，未发起 MCP 连接。",
            }
            result["ok"] = False
        else:
            try:
                ping = asyncio.run(
                    mcp_client.ping(args.config, timeout_seconds=args.timeout)
                )
            except SkillError as exc:
                ping = {"ok": False, "error": str(exc)}
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exc:
                public = mcp_client.unwrap_public_error(exc)
                ping = {
                    "ok": False,
                    "error": (
                        str(public)
                        if isinstance(public, SkillError)
                        else "MCP ping 发生未预期错误；请检查服务与配置。"
                    ),
                }
            result["ping"] = ping
            if not ping.get("ok"):
                result["ok"] = False

    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
