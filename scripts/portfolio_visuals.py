"""Select one visual from frozen counts and their known denominators."""
from __future__ import annotations

import re
from collections import defaultdict

_SIZE_TIERS = ('大型企业', '中型企业', '小型企业', '微型企业')
_MISSING = {'未知', '未披露', '未查询', '无法判断', '不详', '不适用', '无数据', '暂无',
            'n/a', 'na', 'n.a.', 'unknown', 'null', 'none', '-', '—',
            '未命名', '未命名行', ''}


def _unnamed(label):
    missing = ('未返回', '未披露', '无法判断', '未查询', '未查到', '缺报', '缺失', '不适用')
    return label.casefold() in _MISSING or any(term in label for term in missing)


def _counted(row):
    count = row['H']
    return count is not None and (
        count > 0 or (count == 0 and row['K'] is not None)
    )


def _bars(rows):
    items = [(r['label'], r['H']) for r in rows
             if _counted(r) and not _unnamed(r['label'])]
    if len(items) < 2 or not any(count for _, count in items):
        return None
    if len({label for label, _ in items}) != len(items):
        return None
    shown = items[:12]
    notes = []
    if len(shown) < len(items):
        notes.append(f'图中列前 {len(shown)} 项，其余见明细。')
    if len(items) < len(rows):
        notes.append('没有可用记录的类别未入图。')
    known = {r['K'] for r in rows}
    if None in known:
        notes.append('只计已有记录，不据此计算占比。')
    elif len(known) == 1:
        notes.append(f'按 {next(iter(known))} 家的有效资料计数。')
    else:
        notes.append('各项所用资料范围不同，图中只比较家数。')
    spec = dict(
        type='bar', names=[name for name, _ in shown],
        values=[count for _, count in shown],
        orient='h', inverse=True, zero_start=True,
        value_unit='家', value_label='企业数（家）', safe_tooltip=True,
        frame=[828, max(185, 58 + 38 * len(shown)), 334], note=''.join(notes),
    )
    if any('核心主力客群' in name or '垂直协同客群' in name for name, _ in shown):
        spec['bar_colors'] = [
            '#0f3b69' if '核心主力客群' in name else
            '#0e8a87' if '垂直协同客群' in name else
            '#c98223' if '待清洗' in name else '#5c7fa3'
            for name, _ in shown
        ]
    elif any('当前高危' in name or '近12月一般涉诉' in name or '全周期低风险清洁' in name for name, _ in shown):
        spec['bar_colors'] = [
            '#c92a2a' if '当前高危' in name else
            '#d97706' if '近12月一般涉诉' in name else
            '#64748b' if '历史已结' in name else '#0f766e'
            for name, _ in shown
        ]
    return spec


def _matrix(panel):
    cells = {}
    for r in panel['rows']:
        label, column = r['label'], r['column']
        if _unnamed(label) or _unnamed(column) or not _counted(r):
            continue
        if (label, column) in cells:
            return None
        cells[label, column] = r['H']
    rows = list(dict.fromkeys(row for row, _ in cells))
    columns = list(dict.fromkeys(column for _, column in cells))
    if len(cells) < 3 or len(rows) < 2 or len(columns) < 2:
        return None
    shown_rows, shown_columns = rows[:18], columns[:10]
    plotted = [
        {'row': row, 'column': col, 'value': cells[row, col]}
        for row in shown_rows for col in shown_columns if (row, col) in cells
    ]
    max_count = max((cell['value'] for cell in plotted), default=0)
    if len(plotted) < 3 or not max_count:
        return None
    row_label = panel.get('row_label')
    col_label = panel.get('column_label')
    notes = ([f'左侧是{row_label}，下方是{col_label}；格内数字是企业数。']
             if row_label and col_label
             else ['格内数字是同时符合两项条件的企业数。'])
    if len(plotted) < len(shown_rows) * len(shown_columns):
        notes.append('空白表示该组合未列出，不按 0 计。')
    if len(shown_rows) != len(rows) or len(shown_columns) != len(columns):
        notes.append(f'图中列前 {len(shown_rows)} 行、{len(shown_columns)} 列；其余见明细。')
    axis_width = min(240, max(84, 12 * max(map(len, shown_rows)) + 18))
    width = max(550, axis_width + 80 * len(shown_columns) + 24)
    compact = (334 if len(shown_columns) <= 3 and axis_width <= 176
               and max(map(len, shown_columns)) <= 4 else None)
    return dict(
        type='heatmap', rows=shown_rows, columns=shown_columns, cells=plotted,
        value_label=panel['value_label'] or '企业数', value_unit='家',
        colors=['#f1f6fb', '#9ec5e8', '#154b82'], inverse=True,
        value_domain=[0, max_count],
        frame=[width, max(210, 76 + 30 * len(shown_rows)), compact],
        note=''.join(notes),
    )


def _composition(rows):
    by_group = defaultdict(dict)
    for r in rows:
        label, column = r['label'], r['column']
        if column not in _SIZE_TIERS or not r['K'] or not _counted(r):
            return None
        if column in by_group[label]:
            return None
        by_group[label][column] = r
    if len(by_group) != 2:
        return None
    categories = [tier for tier in _SIZE_TIERS
                  if any(tier in cells for cells in by_group.values())]
    if len(categories) < 2:
        return None
    groups, comparable = [], set()
    for label, cells in by_group.items():
        if len(cells) != len(categories):
            return None
        known_row = next(iter(cells.values()))
        size_known = set(known_row['known_ids'])
        if len(size_known) != known_row['K'] or comparable & size_known:
            return None
        counted_ids = set()
        for row in cells.values():
            ids = set(row['subject_ids'])
            if (set(row['known_ids']) != size_known or
                    row['K'] != len(size_known) or
                    row['H'] != len(ids) or ids & counted_ids):
                return None
            counted_ids.update(ids)
        if counted_ids != size_known:
            return None
        comparable.update(size_known)
        # The frozen label carries all members, not the known-size base.
        name = re.sub(r'[（(]\s*\d+\s*家[）)]$', '', label).strip()
        groups.append(dict(name=name, known=len(size_known),
                           counts=[cells[tier]['H'] for tier in categories]))
    return dict(type='composition', groups=groups, categories=categories,
                frame=[828, 196, 334],
                note='以各组有规模记录的企业为分母；图上百分比为约数，具体家数见明细。')


def _rank_scatter(panel):
    keys = ('investment_count', 'branch_count', 'investment_rank', 'branch_rank')
    points = []
    for row in panel['rows']:
        value = row.get('value')
        if isinstance(value, dict) and all(type(value.get(k)) in (int, float) for k in keys):
            inv, branch, x, y = (value[k] for k in keys)
            points.append(dict(name=row['label'], x=x, y=y, x_count=inv, y_count=branch))
    if len(points) < 2:
        return None
    return dict(type='scatter', points=points, frame=[828, 275, 334],
                x_label='对外投资数量名次', y_label='分支机构数量名次',
                x_count_label='对外投资数', y_count_label='分支数',
                x_domain=[0, len(points) + 1], y_domain=[0, len(points) + 1],
                show_labels=False, symbol_size=9, safe_tooltip=True,
                note=f'{len(points)} 家各画一个点；数量相同时取平均名次，重叠点可在明细复核。')


def _pie(panel):
    """A donut is allowed only for one exclusive, explicitly flagged classification."""
    if not panel.get('exclusive'):
        return None
    items = [(r['label'], r['H']) for r in panel['rows']
             if _counted(r) and not _unnamed(r['label'])]
    if len(items) < 2 or not any(count for _, count in items):
        return None
    total = sum(count for _, count in items)
    if total <= 0:
        return None
    return dict(
        type='pie', data=[dict(name=name, value=count) for name, count in items],
        donut=True, frame=[828, 300, 334], value_unit='家',
        note=panel.get('limit') or '仅含已分类企业；未知未入图。',
    )


def _radar(panel):
    axes = panel.get('axes') or []
    series = panel.get('series') or []
    if len(axes) < 3 or len(series) < 2:
        return None
    indicators = []
    for axis in axes:
        name = axis.get('name') if isinstance(axis, dict) else str(axis)
        if not name:
            return None
        indicators.append({'name': name, 'max': 100})
    data = []
    for item in series:
        values = item.get('values') or []
        if len(values) != len(indicators) or any(
                not isinstance(value, (int, float)) or not 0 <= value <= 100
                for value in values):
            return None
        data.append({'name': item.get('name') or '', 'value': [round(float(v), 1) for v in values]})
    return dict(
        type='radar', indicators=indicators, series=data,
        frame=[828, 420, 334], value_unit='%',
        note=panel.get('limit') or '各轴为独立覆盖率，不是综合评分。',
    )


def plan_visual(panel):
    if panel['display'] == 'bar':
        spec = _bars(panel['rows'])
    elif panel['display'] == 'matrix':
        spec = (_composition(panel['rows']) if panel.get('cohort_key')
                else _matrix(panel))
    elif panel['display'] == 'scatter':
        spec = _rank_scatter(panel)
    elif panel['display'] == 'pie':
        spec = _pie(panel)
    elif panel['display'] == 'radar':
        spec = _radar(panel)
    else:
        return None
    if spec is not None:
        spec.update(title=panel['title'], layout='portfolio')
    return spec
