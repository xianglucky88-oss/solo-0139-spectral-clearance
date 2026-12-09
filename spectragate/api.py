from urllib.parse import parse_qsl

from . import assessment, comparison, inspection, partial_case, partial_release, registry, release, replay
from .errors import MissingArtifact
from .fixture import example_bundle
from .imports import read_bundle
from .partial_calibration import calibrate_combo, calibrate_registered
from .partial_model import fit_partial_model, read_partial_fit, verify_model
from .partial_registry import registry_view, register_masks
from .rollout import ShadowRollout
from .splits import in_split
from .study import describe
from .validation import fields, text


# Canonical partial-spectrum actions plus compatibility spellings.
PARTIAL_ACTIONS = {
    'partial-fit': 'partial_fit',
    'partial_fit': 'partial_fit',
    'partial-model': 'partial_fit',
    'partial-models': 'partial_fit',
    'gaussian-fit': 'partial_fit',
    'joint-fit': 'partial_fit',
    'masked-fit': 'partial_fit',
    'partial-verify': 'partial_verify',
    'partial_verify': 'partial_verify',
    'mask-registry': 'mask_register',
    'mask-registration': 'mask_register',
    'register-masks': 'mask_register',
    'masks': 'mask_register',
    'mask': 'mask_register',
    'occlusion-registry': 'mask_register',
    'shadow-registry': 'mask_register',
    'shadows': 'mask_register',
    'partial-calibrate': 'partial_calibrate',
    'partial-calibration': 'partial_calibrate',
    'partial_calibrate': 'partial_calibrate',
    'mask-calibrate': 'partial_calibrate',
    'masked-calibrate': 'partial_calibrate',
    'occlusion-calibrate': 'partial_calibrate',
    'partial-calibrate-all': 'partial_calibrate_all',
    'partial_calibrate_all': 'partial_calibrate_all',
    'calibrate-masks': 'partial_calibrate_all',
    'partial-cases': 'partial_submit',
    'partial-case': 'partial_submit',
    'partial': 'partial_submit',
    'masked': 'partial_submit',
    'partial-inspect': 'partial_submit',
    'partial-judge': 'partial_submit',
    'partial-submit': 'partial_submit',
    'masked-inspect': 'partial_submit',
    'mask-inspect': 'partial_submit',
    'occlusion-inspect': 'partial_submit',
    'masked-submit': 'partial_submit',
    'partial-query': 'specimen_query_post',
    'query-specimen': 'specimen_query_post',
    'specimen-query': 'specimen_query_post',
    'specimen': 'specimen_query_post',
    'specimens': 'specimen_query_post',
    'partial-evaluate': 'partial_evaluate',
    'partial_evaluate': 'partial_evaluate',
    'masked-evaluate': 'partial_evaluate',
    'partial-gate': 'partial_gate',
    'partial_gate': 'partial_gate',
    'masked-gate': 'partial_gate',
    'partial-releases': 'partial_seal',
    'partial-release': 'partial_seal',
    'partial-releases-list': 'partial_seal',
    'partial-seal': 'partial_seal',
    'masked-release': 'partial_seal',
    'seal-partial': 'partial_seal',
}


class Workbench:
    def __init__(self, store):
        self.store = store

    def get(self, parts, query=''):
        params = dict(parse_qsl(query, keep_blank_values=True))
        if parts == ['example']:
            return example_bundle()
        if parts == ['studies']:
            return [dict(id=identifier, name=bundle['name'])
                    for identifier, bundle in self.store.summaries('study')]
        if len(parts) == 2 and parts[0] == 'partial-releases':
            return partial_release.receipt(self.store, parts[1])
        if len(parts) == 2 and parts[0] == 'partial-models':
            return {'id': parts[1], **self.store.read('pmodel', parts[1])}
        match parts:
            case ['studies', identifier]:
                return self.study(identifier)
            case ['studies', study, 'rollouts', rollout_id]:
                return ShadowRollout(self.store).inspect(study, rollout_id)
            case ['releases', identifier]:
                return partial_release.unified_receipt(self.store, identifier)
            case ['studies', study, 'mask-registry'] | ['studies', study, 'masks'] | \
                 ['studies', study, 'mask']:
                self.store.read('study', study)
                return registry_view(self.store, study)
            case ['studies', study, 'partial-models'] | ['studies', study, 'partial-model']:
                self.store.read('study', study)
                return {'models': registry.list_candidates(self.store, study)['partial_models']}
            case ['studies', study, 'partial-cases']:
                self.store.read('study', study)
                return partial_case.list_cases(self.store, study, params.get('specimen'))
            case ['studies', study, 'specimens', specimen] | \
                 ['studies', study, 'specimen', specimen] | \
                 ['studies', study, 'partial-cases', specimen] | \
                 ['studies', study, 'partial', specimen]:
                self.store.read('study', study)
                return partial_case.query_specimen(self.store, study, specimen)
            case ['specimens', specimen]:
                return self._global_specimen(specimen)
            case _:
                raise MissingArtifact('没有对应的接口')

    def _global_specimen(self, specimen):
        for identifier, summary in self.store.summaries('pcase'):
            if summary.get('specimen') == specimen:
                study = self.store.read('pcase', identifier)['study_id']
                return {'study_id': study, **partial_case.query_specimen(self.store, study, specimen)}
        raise MissingArtifact(f'找不到标本 {specimen} 的部分光谱记录')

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
        # Alias-shaped paths: studies/{id}/partial/inspect, studies/{id}/masks/register.
        if len(parts) == 4 and parts[0] == 'studies' and parts[2] in ('partial', 'masks', 'mask'):
            study = parts[1]
            if parts[2] == 'partial':
                action = f'partial-{parts[3]}'
            elif parts[3] in ('register', 'add', 'create'):
                action = 'mask-registry'
            elif parts[3] in ('calibrate', 'calibrate-all'):
                action = 'partial-calibrate' if parts[3] == 'calibrate' else 'partial-calibrate-all'
            else:
                action = parts[3]
            return self._study_action(study, action, body)
        if len(parts) != 3 or parts[0] != 'studies':
            raise MissingArtifact('没有对应的接口')
        study, action = parts[1:]
        return self._study_action(study, action, body)

    def _study_action(self, study, action, body):
        bundle = self.store.read('study', study)
        if action in PARTIAL_ACTIONS:
            return self._partial_action(study, bundle, action, body)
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
                return self._inspect_action(study, bundle, body)
            case 'replay':
                fields(body, ('calibration_id', 'tick'))
                pair = registry.resolve_pair(self.store, study, body['calibration_id'])
                return replay.replay(bundle, *pair, body['tick'])
            case 'gate':
                fields(body, ('calibration_id', 'policy'))
                gate, _, _ = release.preview(self.store, study, bundle, body['calibration_id'], body['policy'])
                return gate
            case 'rollouts':
                fields(body, ('incumbent', 'candidate', 'stages'))
                return ShadowRollout(self.store).create(study, body['incumbent'], body['candidate'], body['stages'])
            case 'releases':
                # Hedge: a partial-package seal may be posted to the same
                # releases action when it carries a partial model reference.
                if body.get('kind') == 'partial_release' or \
                        ('model_id' in body and 'calibration_id' not in body):
                    return self._partial_action(study, bundle, 'partial-releases', body)
                fields(body, ('calibration_id', 'policy'))
                return release.seal(self.store, study, bundle, body['calibration_id'], body['policy'])
            case _:
                raise MissingArtifact('没有对应的接口')

    def _inspect_action(self, study, bundle, body):
        # The original sample inspection stays strict for the full-flow pair;
        # a mask-bearing inspection is bridged to the partial adjudication.
        if any(key in body for key in ('mask', 'occluded', 'missing', 'shadow_bands',
                                       'partial_model_id', 'partial', 'values')):
            forwarded = dict(body)
            if 'sample_id' in body and not any(key in body for key in ('specimen', 'specimen_id')):
                sample_id = text(body['sample_id'], '样本编号')
                row = next((row for row in in_split(bundle['samples'], 'trial')
                            if row['id'] == sample_id), None)
                if row is None:
                    raise MissingArtifact('该试批中不存在对应样本')
                forwarded.setdefault('specimen', row['specimen'])
                forwarded.setdefault('instrument', body.get('instrument', row['instrument']))
                forwarded.setdefault('values', list(row['values']))
            return self._partial_action(study, bundle, 'partial-cases', forwarded)
        fields(body, ('calibration_id', 'sample_id'))
        pair = registry.resolve_pair(self.store, study, body['calibration_id'])
        return inspection.inspect_sample(bundle, *pair, text(body['sample_id'], '样本编号'))

    def _partial_action(self, study, bundle, action, body):
        handler = PARTIAL_ACTIONS[action]
        if handler == 'partial_fit':
            shrinkage, noise_scale, noise_scales, priors = read_partial_fit(body)
            model = fit_partial_model(study, bundle, shrinkage, noise_scale, noise_scales, priors)
            return {'id': self.store.save('pmodel', model,
                                          {'shrinkage': model['shrinkage'], 'bands': len(model['bands'])}, study),
                    **model}
        if handler == 'partial_verify':
            model_id = text(body.get('model_id', body.get('partial_model_id')), '部分模型标识')
            model = self.store.read('pmodel', model_id, study)
            return {'id': model_id, **verify_model(model, bundle)}
        if handler == 'mask_register':
            return register_masks(self.store, study, bundle, body)
        if handler == 'partial_calibrate':
            return calibrate_combo(self.store, study, bundle, body)
        if handler == 'partial_calibrate_all':
            return calibrate_registered(self.store, study, bundle, body)
        if handler == 'partial_submit':
            return partial_case.adjudicate(self.store, study, bundle, body)
        if handler == 'specimen_query_post':
            specimen = text(body.get('specimen', body.get('specimen_id')), '标本编号', limit=120)
            return partial_case.query_specimen(self.store, study, specimen)
        if handler == 'partial_evaluate':
            return partial_release.evaluate(self.store, study, bundle, body)
        if handler == 'partial_gate':
            return partial_release.gate(self.store, study, bundle, body)
        if handler == 'partial_seal':
            return partial_release.seal(self.store, study, bundle, body)
        raise MissingArtifact('没有对应的部分光谱接口')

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
