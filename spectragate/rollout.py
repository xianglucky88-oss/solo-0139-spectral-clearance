from .clock import MAX_TICK
from .confidence_plan import assess_confidence_look, attach_stage_throughs, read_confidence
from .documents import artifact_id
from .errors import InputError
from .rollout_state import RolloutConflict, RolloutState
from .shadow_policy import assess_stage, read_stages
from .validation import integer, text


class ShadowRollout:
    """Pair sealed releases on delayed-truth windows before selecting an active release.

    两种计划模式：

    * 传统点估计模式（创建请求不含风险上限/confidence 配置）：逐阶段窗口
      评估，最后阶段通过才晋升，未通过置 blocked，保持既有接口契约；
    * 有限样本置信模式（含 ``risk_cap`` 或 ``confidence``）：按预定累计
      核验时点做配对风险差单侧界与跨单元风险额度记账，任一时点所有工位
      两项上界达标即晋升，否则继续累计，末次不达标留用原版。
    """

    def __init__(self, artifacts):
        self.artifacts = artifacts
        self.events = RolloutState(artifacts)

    def create(self, study, incumbent, candidate, stages, body=None):
        incumbent, candidate = text(incumbent, '当前放行编号'), text(candidate, '候选放行编号')
        if incumbent == candidate:
            raise InputError('灰度发布需要两个不同的放行记录')
        self.artifacts.read('release', incumbent, study)
        self.artifacts.read('release', candidate, study)
        normalized_stages = read_stages(stages)
        design = dict(study_id=study, incumbent=incumbent, candidate=candidate,
                      stages=normalized_stages)
        document = dict(**design, id=artifact_id('rollout', design), revision=0, stage=0,
                       status='observing', active_release=incumbent, last_tick=None, report=None)

        config = read_confidence(body or {}, self._trial_instruments(study),
                                 len(normalized_stages))
        if config is not None:
            attach_stage_throughs(config, normalized_stages)
            # 风险配置参与内容标识：不同风险上限/工位/额度的计划是不同计划。
            document.update(config)
            document['look_index'] = 0
            document['id'] = artifact_id('rollout', {**design, 'confidence': config})
        return self.events.create(document)

    def _trial_instruments(self, study):
        from .splits import in_split
        bundle = self.artifacts.read('study', study)
        return sorted({row['instrument'] for row in in_split(bundle['samples'], 'trial')})

    def inspect(self, study, rollout):
        view = self.events.read(study, rollout)
        return {'current': view, 'history': [
            {key: item[key] for key in ('revision', 'stage', 'status', 'active_release', 'last_tick', 'report')}
            for item in self.events.history(study, rollout)[:view['revision'] + 1]
        ]}

    def _expected(self, study, rollout, expected):
        if type(expected) is not int or expected < 0:
            raise InputError('灰度记录版本必须为非负整数')
        value = self.events.read(study, rollout)
        if expected != value['revision']:
            raise RolloutConflict('灰度计划已更新，请重新读取观测记录')
        return value

    def observe(self, study, rollout, *, expected, tick):
        previous = self._expected(study, rollout, expected)
        if previous['status'] != 'observing':
            raise InputError('该灰度计划已结束观测')
        tick = integer(tick, '观测截点', 0, MAX_TICK)
        if previous['last_tick'] is not None and tick < previous['last_tick']:
            raise InputError('观测截点不可倒退')
        if previous.get('mode') == 'confidence':
            return self._observe_confidence(previous, expected, tick)

        stage = previous['stage']
        releases = tuple(self.artifacts.read('release', previous[key], study) for key in ('incumbent', 'candidate'))
        bundle = self.artifacts.read('study', study)
        lower = previous['stages'][stage - 1]['through'] if stage else -1
        report = assess_stage(bundle, releases, lower, previous['stages'][stage], tick)
        update = dict(previous, revision=expected + 1, last_tick=tick, report=report)
        if report['decision'] == 'pass':
            update['stage'] += 1
            if update['stage'] == len(update['stages']):
                update.update(status='promoted', active_release=previous['candidate'])
        elif report['decision'] == 'reject':
            update['status'] = 'blocked'
        elif tick == previous['last_tick'] and report == previous['report']:
            return previous
        return self.events.publish(previous, update)

    def _observe_confidence(self, previous, expected, tick):
        """置信模式状态机：等待不耗机会；达标即晋升；不达标继续累计；末次留用原版。"""
        look = previous['look_index']
        stages = previous['stages']
        if look >= len(stages):
            raise InputError('灰度计划已完成全部核验')
        stage = stages[look]
        study = previous['study_id']
        releases = tuple(self.artifacts.read('release', previous[key], study)
                         for key in ('incumbent', 'candidate'))
        bundle = self.artifacts.read('study', study)
        config = {key: previous[key] for key in ('mode', 'risk_cap', 'confidence_method',
                                                 'stations', 'budget')}
        report = assess_confidence_look(config, bundle, releases, stage, look, tick)

        # 同一截点的重复查询且报告不变：不新增事件、不增加核验机会。
        if tick == previous['last_tick'] and report == previous.get('report'):
            return previous

        update = dict(previous, revision=expected + 1, last_tick=tick, report=report)
        decision = report['decision']
        if decision == 'promote':
            update.update(look_index=look + 1, stage=look + 1,
                          status='promoted', active_release=previous['candidate'])
        elif decision == 'retain':
            update.update(look_index=look + 1, stage=look + 1,
                          status='retained', active_release=previous['incumbent'])
        elif decision == 'continue':
            update.update(look_index=look + 1, stage=look + 1)
        # decision == 'wait'：look_index 保持不变，该核验机会尚未开启/消耗。
        return self.events.publish(previous, update)

    def rollback(self, study, rollout, *, expected, reason):
        previous = self._expected(study, rollout, expected)
        why = text(reason, '回滚原因')
        if previous['status'] != 'promoted':
            raise InputError('只有已晋升计划可回滚')
        update = dict(previous, revision=expected + 1, status='rolled_back', active_release=previous['incumbent'],
                      report={'decision': 'rollback', 'reason': why})
        return self.events.publish(previous, update)
