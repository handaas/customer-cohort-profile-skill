"""Read one CSV/XLSX sheet. Only the explicitly selected columns leave the reader."""
from __future__ import annotations

import csv
import re
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from unicodedata import normalize
from zipfile import BadZipFile

from common import SkillError

NAMES = ('企业名称', '公司名称', '企业全称', '公司全称', '客户名称', 'enterprise_name')
CODES = ('统一社会信用代码', '社会信用代码', '信用代码', 'social_credit_code')
CREDIT = re.compile(r'[0-9A-HJ-NP-RT-UW-Y]{18}\Z')
MAX_ROWS = 100_000

_DELETE_MARKERS = (
    '(删除)', '（删除）', '[删除]', '【删除】', '已删除', '待删除', '待删',
    '作废', '(作废)', '（作废）', '(无效)', '（无效）', '(停用)', '（停用）',
)
_ENTITY_SUFFIXES = (
    '公司', '厂', '中心', '集团', '医院', '银行', '学校', '大学', '学院',
    '研究院', '研究所', '事务所', '合作社', '协会', '商会', '学会',
    '局', '院', '所', '馆', '店', '社', '行', '部', '站', '堂', '园', '场',
)
_TEST_TOKEN_RE = re.compile(
    r'(?:^|[\s_\-()（）\[\]【】0-9])(test|demo|sample|dummy|placeholder|asdf|qwer|xxxx|zhz)(?:$|[\s_\-()（）\[\]【】0-9])',
    re.IGNORECASE,
)
_SHORT_ASCII_ONLY_RE = re.compile(r'^[A-Za-z0-9_\-]{1,4}$')


def classify_suspect_name(name: str | None, *, social_credit_code: str | None = None) -> str | None:
    """Detect likely test, deleted, or invalid short roster names without silent deletion."""
    if not isinstance(name, str):
        return None
    cleaned = name.strip()
    if not cleaned:
        return None
    if any(marker in cleaned for marker in _DELETE_MARKERS):
        return '含删除/作废标记'
    if '测试' in cleaned or _TEST_TOKEN_RE.search(cleaned):
        return '命中测试/占位关键词'
    has_valid_code = bool(isinstance(social_credit_code, str) and CREDIT.fullmatch(social_credit_code.strip().upper()))
    if not has_valid_code:
        if _SHORT_ASCII_ONLY_RE.fullmatch(cleaned):
            return '名称过短（≤4位字母/数字且无有效信用代码）'
        if len(cleaned) <= 4 and not any(cleaned.endswith(suf) or suf in cleaned for suf in _ENTITY_SUFFIXES):
            return '名称过短（≤4字符且无企业实体后缀）'
    return None


def detect_suspect_rows(rows) -> list[dict]:
    """Return a non-destructive suggested-exclusion list for user review before live dispatch."""
    suspects: list[dict] = []
    for row in rows:
        if not isinstance(row, dict) or row.get('input_issue'):
            continue
        reason = classify_suspect_name(
            row.get('enterprise_name'),
            social_credit_code=row.get('social_credit_code'),
        )
        if reason:
            suspects.append({
                'row_id': row.get('row_id'),
                'source_row_number': row.get('source_row_number'),
                'enterprise_name': row.get('enterprise_name'),
                'reason': reason,
            })
    return suspects

# These terms are suitable for reading a name, not for identifying operations.
_NAME_DIRECTIONS = (
    ('塑料和高分子材料相关企业', ('塑料', '塑胶', '树脂', '橡塑', '高分子', '注塑')),
    ('物流运输相关企业', ('物流', '货运', '货代', '仓储', '供应链管理')),
    ('汽车及零部件相关企业', ('汽车', '汽配', '车辆维修', '车用零部件')),
    ('建筑工程相关企业', ('建设工程', '建筑工程', '建筑装饰', '工程监理')),
    ('医疗和医药相关企业', ('医疗器械', '制药', '医药', '药房', '医院', '诊所')),
    ('餐饮食品相关企业', ('食品', '餐饮', '烘焙', '乳业')),
    ('纺织服装相关企业', ('纺织', '服装', '印染', '织造')),
    ('工业设备相关企业', ('机械设备', '自动化设备', '机床', '工业机器人', '仪器仪表')),
    ('化工相关企业', ('化工', '石化', '化学原料', '涂料')),
)


def roster_business_hint(rows):
    """Describe at most one clear direction from distinct supplied names, without any lookups."""
    names = {''.join(normalize('NFKC', row['enterprise_name']).casefold().split())
             for row in rows if row.get('enterprise_name') and not row.get('input_issue')}
    names.discard('')
    candidates = []
    for label, terms in _NAME_DIRECTIONS:
        term_counts = Counter()
        hits = 0
        for name in names:
            matched = [term for term in terms if term in name]
            if matched:
                hits += 1
                term_counts.update(matched)
        candidates.append((hits, label, sorted(term_counts, key=lambda t: (-term_counts[t], t))[:3]))
    candidates.sort(reverse=True)
    hits, label, terms = candidates[0]
    if hits < 2 or 8 * hits < len(names) or 4 * hits < 5 * candidates[1][0]:
        return None
    words = '、'.join(f'“{term}”' for term in terms)
    return dict(matched_names=hits, distinct_names=len(names), direction=label, terms=terms,
                observation=f'我先看了一下名单：{len(names)} 个不同的企业名称里，有 {hits} 个带有'
                            f'{words}等字样，像是有一批{label}。这只是从名字看出的线索。')


def _value(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, str):
        return value.strip()
    return value


def _rows(table, name_col, code_col, local_columns):
    headers = [str(value or '').strip() for value in next(table, ())]
    repeats = Counter(headers)
    def pick(requested, aliases):
        found = [h for h in (aliases if requested is None else [requested]) if h in repeats]
        if len(found) > 1 or any(repeats[h] != 1 for h in found):
            raise SkillError('身份列不唯一；请用 --name-column / --credit-column 指定唯一列名，重名列先改名。')
        if requested and not found:
            raise SkillError('指定的身份列不存在；请检查表头。')
        return found[0] if found else None
    name, code = pick(name_col, NAMES), pick(code_col, CODES)
    if not name and not code:
        raise SkillError('没有找到企业名称或信用代码列；请显式指定表头。')
    if len(set(local_columns)) != len(local_columns) or any(repeats[h] != 1 or h in (name, code) for h in local_columns):
        raise SkillError('授权的本地列必须存在、唯一，且不得是身份列。')
    indexes = {h: headers.index(h) for h in (name, code, *local_columns) if h}
    rows = []
    for n, values in enumerate(table, 2):
        if not any(v is not None and v != '' for v in values):
            continue
        if len(rows) >= MAX_ROWS:
            raise SkillError('一个批次最多接收 100000 个非空名单行；请按业务线拆批。')
        def get(h):
            i = indexes.get(h)
            return _value(values[i]) if i is not None and i < len(values) else None
        row = {'row_id': f'row_{n}', 'source_row_number': n, 'local': {h: get(h) for h in local_columns}}
        raw_name, raw_code = get(name), get(code)
        if raw_name not in (None, ''):
            row['enterprise_name'] = str(raw_name)
        if raw_code not in (None, ''):
            row['social_credit_code'] = str(raw_code).upper()
        if not row.get('enterprise_name') and not row.get('social_credit_code'):
            row['input_issue'] = '身份列为空'
        elif row.get('social_credit_code') and not CREDIT.fullmatch(row['social_credit_code']):
            row['input_issue'] = '信用代码格式无效；不自动改按名称匹配'
        elif row.get('enterprise_name', '').startswith('=') or len(row.get('enterprise_name', '')) > 300:
            row['input_issue'] = '企业名称为公式或超长，需核对原表'
        rows.append(row)
    if not rows:
        raise SkillError('所选工作表没有非空数据行。')
    return rows


def load_roster(path, *, sheet=None, name_column=None, credit_column=None, local_columns=()):
    path = Path(path)
    try:
        if path.suffix.lower() == '.csv':
            if sheet:
                raise SkillError('CSV 不含工作表，不应指定 --sheet。')
            for encoding in ('utf-8-sig', 'gb18030'):
                try:
                    with path.open(encoding=encoding, newline='') as fp:
                        return _rows(csv.reader(fp, strict=True), name_column, credit_column, local_columns)
                except UnicodeDecodeError:
                    continue
            raise SkillError('CSV 编码不是 UTF-8 或 GB18030。')
        if path.suffix.lower() == '.xlsx':
            from openpyxl import load_workbook
            wb = load_workbook(path, read_only=True, data_only=False, keep_links=False)
            try:
                if not sheet and len(wb.sheetnames) != 1:
                    raise SkillError('Excel 有多个工作表，请用 --sheet 指定一个：' + '、'.join(wb.sheetnames))
                if sheet and sheet not in wb.sheetnames:
                    raise SkillError('指定的工作表不存在。')
                table = wb[sheet or wb.sheetnames[0]].iter_rows(values_only=True)
                return _rows(iter(table), name_column, credit_column, local_columns)
            finally:
                wb.close()
    except (OSError, BadZipFile, csv.Error):
        raise SkillError('无法读取名单文件；请检查路径、格式和权限。') from None
    raise SkillError('仅接受 UTF-8/GB18030 CSV 或 .xlsx 名单。')


def identity_rows(rows, *, exclude_suspects: bool = False):
    fields = ('row_id', 'source_row_number', 'enterprise_name', 'social_credit_code')
    excluded_ids = {item['row_id'] for item in detect_suspect_rows(rows)} if exclude_suspects else set()
    return [
        {k: r[k] for k in fields if k in r}
        for r in rows
        if not r.get('input_issue') and r.get('row_id') not in excluded_ids
    ]
