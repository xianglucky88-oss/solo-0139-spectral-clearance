from .clock import MAX_TICK
from .documents import artifact_id
from .errors import InputError
from .rollout_state import RolloutConflict, RolloutState
from .shadow_policy import assess_stage, read_stages
from .validation import integer, text


class ShadowRollout:
    """Pair sealed releases on delayed-truth windows before selecting an active release."""

    def __init__(self, artifacts, bundle_loader=None):
        self.artifacts = artifacts
        self.bundle_loader = bundle_loader or (lambda study: artifacts.read('study', study))
        self.events = RolloutState(artifacts)

    def create(self, study, incumbent, candidate, stages):
        incumbent, candidate = text(incumbent, '当前放行编号'), text(candidate, '候选放行编号')
        if incumbent == candidate:
            raise InputError('灰度发布需要两个不同的放行记录')
        self.artifacts.read('release', incumbent, study)
        self.artifacts.read('release', candidate, study)
        design = dict(study_id=study, incumbent=incumbent, candidate=candidate, stages=read_stages(stages))
        return self.events.create(dict(**design, id=artifact_id('rollout', design), revision=0, stage=0,
                                       status='observing', active_release=incumbent, last_tick=None, report=None))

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
        stage = previous['stage']
        releases = tuple(self.artifacts.read('release', previous[key], study) for key in ('incumbent', 'candidate'))
        bundle = self.bundle_loader(study)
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

    def rollback(self, study, rollout, *, expected, reason):
        previous = self._expected(study, rollout, expected)
        why = text(reason, '回滚原因')
        if previous['status'] != 'promoted':
            raise InputError('只有已晋升计划可回滚')
        update = dict(previous, revision=expected + 1, status='rolled_back', active_release=previous['incumbent'],
                      report={'decision': 'rollback', 'reason': why})
        return self.events.publish(previous, update)
