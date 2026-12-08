from . import assessment, comparison, inspection, registry, release, replay
from .errors import MissingArtifact
from .fixture import example_bundle
from .imports import read_bundle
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
            case 'releases':
                fields(body, ('calibration_id', 'policy'))
                return release.seal(self.store, study, bundle, body['calibration_id'], body['policy'])
            case _:
                raise MissingArtifact('没有对应的接口')
