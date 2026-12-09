"""把置信灰度计划的额度表与逐核验配对证据渲染成可公布的 Markdown 台账。"""

from .paired_risk import METRIC_LABELS


def _fmt(value, digits=6):
    if value is None:
        return '—'
    if isinstance(value, bool):
        return '是' if value else '否'
    if isinstance(value, float):
        return f'{value:.{digits}f}'
    return str(value)


def render_budget_table(budget):
    lines = ['### 各核验风险额度（联合记账）', '',
             '| 核验 k | 累计采样边界 through | 该核验总额度 q_k | 每工位每指标 α | 累计额度 |',
             '| --- | --- | --- | --- | --- |']
    for look in budget['looks']:
        lines.append(f"| {look['look']} | {look['through']} | {_fmt(look['quota'])} "
                     f"| {_fmt(look['cell_alpha'], 8)} | {_fmt(look['cumulative_quota'])} |")
    lines += ['',
              f"- 全计划误放行风险上限 `risk_cap = {_fmt(budget['risk_cap'], 8)}`",
              f"- 分配方案：`{budget['scheme']}`；工位 × 指标 × 核验单元数："
              f"{len(budget['stations'])} × {len(budget['metrics'])} × {budget['look_count']}",
              f"- 全部单元显著性之和 = {_fmt(budget['accounted_cell_alpha'], 8)}"
              f"（≤ {_fmt(budget['risk_cap'], 8)}，并事件界保证跨工位、指标、时点的误放行风险不超过上限）",
              '']
    return '\n'.join(lines)


def render_cell_table(cells):
    if not cells:
        return '（真值未齐或窗口未关，本次等待未产生正式界；额度已在计划表中预留）\n'
    lines = ['### 配对计数与风险差单侧上界', '',
             '方向约定：`new_only`=候选新增不利（d=+1），`old_only`=候选消除不利（d=-1），'
             '`both`=两版共同不利，`neither`=共同无不利。', '',
             '| 核验 | 工位 | 指标 | n | 共同不利 | 原版独发 | 候选独发 | 共同无事 | '
             '点估计 RD | α | 单侧上界 UCB | 限额 L | 达标 |',
             '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |']
    for cell in cells:
        c = cell['counts']
        label = METRIC_LABELS.get(cell['metric'], cell['metric'])
        lines.append(
            f"| {cell['look']} | {cell['station']} | {label} | {c['n']} | {c['both']} "
            f"| {c['old_only']} | {c['new_only']} | {c['neither']} "
            f"| {_fmt(c['observed_rd'])} | {_fmt(cell['alpha'], 8)} "
            f"| {_fmt(cell['upper_bound'])} | {_fmt(cell['limit'])} "
            f"| {'✅' if cell['passed'] else '❌'} |")
    lines.append('')
    return '\n'.join(lines)


def render_report_section(report):
    decision_text = {
        'wait': '等待（不消耗核验机会）',
        'continue': '未达标，继续累计',
        'promote': '全部单元达标 —— 终结并晋升候选',
        'retain': '末次仍未达标 —— 留用原版',
    }.get(report.get('decision'), report.get('decision'))
    lines = [f"#### 核验 {report.get('look')}（through={report.get('through')}，tick={report.get('tick')}）",
             f"- 结论：**{decision_text}**；原因：`{report.get('reason')}`；"
             f"置信界方法：`{report.get('confidence_method')}`"]
    quota = report.get('quota')
    if quota:
        lines.append(f"- 本核验风险额度：q={_fmt(quota['quota'])}，"
                     f"每工位每指标 α={_fmt(quota['cell_alpha'], 8)}")
    pending = report.get('pending_by_station')
    if pending:
        lines.append('- 真值未齐工位：' + '，'.join(f'{s} 待揭晓 {n} 份' for s, n in pending.items()))
    checks = report.get('checks') or []
    if checks:
        detail = []
        for check in checks:
            item = f"{check.get('instrument')}:{check.get('check')}"
            if 'upper_bound' in check:
                item += f"(UCB={_fmt(check['upper_bound'])} > L={_fmt(check['limit'])})"
            if 'observed_pairs' in check:
                item += f"({check['observed_pairs']}<{check['required_pairs']})"
            detail.append(item)
        lines.append('- 未满足条件：' + '；'.join(detail))
    lines.append('')
    lines.append(render_cell_table(report.get('cells') or []))
    return '\n'.join(lines)


def render_ledger(doc, history_reports=None):
    """渲染单个灰度计划的完整台账。

    ``doc`` 为 GET 取回的 current 文档（含 budget）；``history_reports`` 为
    按修订顺序的各事件 report（可为 None 列表）。
    """
    lines = ['# 置信灰度放行台账', '',
             f"- 灰度计划：`{doc.get('id')}`",
             f"- 试批：`{doc.get('study_id')}`",
             f"- 原版放行：`{doc.get('incumbent')}`；候选放行：`{doc.get('candidate')}`",
             f"- 当前状态：`{doc.get('status')}`；当前生效版本：`{doc.get('active_release')}`",
             f"- 模式：`{doc.get('mode', 'point')}`；下一个待核验时点：`{doc.get('look_index', doc.get('stage'))}`",
             '']
    budget = doc.get('budget')
    if budget:
        lines.append(render_budget_table(budget))
    reports = history_reports if history_reports is not None else [doc.get('report')]
    seen = set()
    for report in reports:
        if not report or report.get('mode') != 'confidence':
            continue
        key = (report.get('look'), report.get('reason'),
               tuple(sorted((c['station'], c['metric'], c['counts']['n'],
                             round(c['upper_bound'], 12)) for c in report.get('cells') or [])))
        if key in seen:
            continue
        seen.add(key)
        lines.append(render_report_section(report))
    return '\n'.join(lines)
