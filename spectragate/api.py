from . import assessment, comparison, inspection, registry, release, replay
from .errors import MissingArtifact
from .fixture import example_bundle
from .imports import read_bundle
from .rollout import ShadowRollout
from .study import describe
from .validation import fields, text


class Workbench:
    def __init__(self, store):
        self.store = store

    def get(self, parts):
        if parts == ['example']:
            return example_bundle()
        if parts == ['studies']:
            return [dict(id=identifier, name=bundle['name'])
                    for identifier, bundle in self.store.summaries('study')]
        match parts:
            case ['studies', identifier]:
                return self.study(identifier)
            case ['studies', study, 'rollouts', rollout_id]:
                return ShadowRollout(self.store).inspect(study, rollout_id)
            case ['studies', study, 'rollouts', rollout_id, 'ledger']:
                from .confidence_ledger import render_ledger
                view = ShadowRollout(self.store).inspect(study, rollout_id)
                return {'rollout': rollout_id,
                        'markdown': render_ledger(view['current'],
                                                 [item['report'] for item in view['history']])}
            case ['releases', identifier]:
                return release.receipt(self.store, identifier)
            case _:
                raise MissingArtifact('没有对应的接口')

    def study(self, identifier):
        bundle = self.store.read('study', identifier)
        return describe(identifier, bundle, registry.list_candidates(self.store, identifier))

    def post(self, parts, body):
        if parts == ['studies']:
            bundle = read_bundle(body)
            identifier = self.store.save('study', bundle, {'name': bundle['name']})
            return self.study(identifier)
        if len(parts) == 5 and parts[0] == 'studies' and parts[2] == 'rollouts':
            return self._rollout_action(parts[1], parts[3], parts[4], body)
        if len(parts) != 3 or parts[0] != 'studies':
            raise MissingArtifact('没有对应的接口')
        study, action = parts[1:]
        bundle = self.store.read('study', study)
        match action:
            case 'fit':
                fields(body, ('shrinkage',))
                return registry.training(self.store, study, bundle, body['shrinkage'])
            case 'calibrate':
                fields(body, ('model_id', 'alpha'))
                return registry.calibration_run(self.store, study, bundle, body['model_id'], body['alpha'])
            case 'compare':
                fields(body, ('left', 'right'))
                left = registry.resolve_pair(self.store, study, body['left'])
                right = registry.resolve_pair(self.store, study, body['right'])
                return comparison.compare(bundle, left, right)
            case 'evaluate':
                fields(body, ('calibration_id',))
                pair = registry.resolve_pair(self.store, study, body['calibration_id'])
                return assessment.evaluate(bundle, *pair)
            case 'inspect':
                fields(body, ('calibration_id', 'sample_id'))
                pair = registry.resolve_pair(self.store, study, body['calibration_id'])
                return inspection.inspect_sample(bundle, *pair, text(body['sample_id'], '样本编号'))
            case 'replay':
                fields(body, ('calibration_id', 'tick'))
                pair = registry.resolve_pair(self.store, study, body['calibration_id'])
                return replay.replay(bundle, *pair, body['tick'])
            case 'gate':
                fields(body, ('calibration_id', 'policy'))
                gate, _, _ = release.preview(self.store, study, bundle, body['calibration_id'], body['policy'])
                return gate
            case 'rollouts':
                fields(body, ('incumbent', 'candidate', 'stages'), optional=(
                    'risk_cap', 'false_release_cap', 'alpha_cap', 'family_alpha_cap',
                    'confidence', 'stations', 'workstations', 'method', 'bound_method',
                    'confidence_method', 'allocation', 'look_quotas'))
                return ShadowRollout(self.store).create(
                    study, body['incumbent'], body['candidate'], body['stages'], body=body)
            case 'releases':
                fields(body, ('calibration_id', 'policy'))
                return release.seal(self.store, study, bundle, body['calibration_id'], body['policy'])
            case _:
                raise MissingArtifact('没有对应的接口')

    def _rollout_action(self, study, rollout, action, body):
        match action:
            case 'observe':
                fields(body, ('expected', 'tick'))
                return ShadowRollout(self.store).observe(study, rollout, expected=body['expected'], tick=body['tick'])
            case 'rollback':
                fields(body, ('expected', 'reason'))
                return ShadowRollout(self.store).rollback(study, rollout, expected=body['expected'], reason=body['reason'])
            case _:
                raise MissingArtifact('没有对应的灰度接口')
