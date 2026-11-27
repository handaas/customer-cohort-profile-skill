"""Local cohort data, immutable identifiers and atomic private state files."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'output'
ROUTES = {r['product_id']: r for r in json.loads((ROOT / 'assets/product-routes.json').read_text(encoding='utf-8'))['products']}
VIEWS = ('identities', 'candidates', 'subjects', 'evidence', 'coverage')
# Analysis editions address immutable report/form artifacts, not upstream data.
DISCOVERY_EDITION = 'cohort-discovery-v1'
OVERVIEW_EDITION = 'cohort-overview-v6'
# Source sentinels, distinct from a numeric zero or an explicit false flag.
MISSING_TEXT = frozenset(('', '-', '--', '—', '–', '/', 'null', 'none', 'nan', 'n/a', 'na',
                          '未公开', '未披露', '未查询', '未返回', '未提供', '暂无', '暂无数据',
                          '无', '无数据', '未知', '不详'))


class SkillError(Exception):
    """Message safe for display; never include HTTP bodies or credentials."""


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def digest(value):
    wire = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return 'sha256:' + hashlib.sha256(wire.encode('utf-8')).hexdigest()


def read_json(path):
    try:
        with Path(path).open(encoding='utf-8-sig') as stream:
            return json.load(stream)
    except (OSError, UnicodeError, ValueError):
        raise SkillError('不能读取所需 JSON 文件；请检查路径、权限及编码。') from None


def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.writing-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(obj, out, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def output_path(path, root=OUTPUT):
    path = Path(path).expanduser().resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise SkillError('所有产物必须保存在本 Skill 的 output/ 批次目录内。')
    return path
