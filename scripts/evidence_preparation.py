"""Build report notes from the same frozen counts used by the analysis."""
from __future__ import annotations


_OUTCOMES = (
    ('duplicate_row', '重复主体行'), ('ambiguous', '有歧义'),
    ('unmatched', '未匹配'), ('excluded', '已排除'), ('not_queried', '未查证'),
)


def processing_notes(report):
    core, subject = report['core_analysis'], report['subject']
    quality = report['data_source'].get('quality_report', {})
    outcomes = quality.get('outcome_counts', {})
    different = '、'.join(
        f'{outcomes[key]} 行{label}' for key, label in _OUTCOMES
        if outcomes.get(key)
    )
    roster = (
        f"从 {len(core['mappings'])} 行名单确认 "
        f"{subject['enterprise_count']} 家独立企业。"
        '同一主体只计一次，原行与匹配结果保留在名单映射中。'
    )
    if different:
        roster += f'其中不另计为独立企业的记录：{different}。'
    count = len(core['evidence'])
    observed = f'本报告保留 {count} 条字段级证据。'
    if partial := quality.get('evidence_status_counts', {}).get('truncated'):
        observed += f'其中 {partial} 条标为截断；不能用截断记录判断某项业务没有出现。'
    observed += '未查、失败或字段缺失不补成零；零值只在上游明确返回时保留。'
    join = ('按确权主体对齐不同来源；有日期的记录只在各自观察期内比较。'
            '证据较薄时只列出现家数，不计算命中率；没有可对照的行业基准，不用样本外数字补结论。')
    return [roster, observed, join]
