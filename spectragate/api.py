from . import assessment, comparison, inspection, registry, release, replay
from .errors import MissingArtifact
from .fixture import example_bundle
from .imports import read_bundle
from .quantitative import example_package as quantitative_example
from .quantitative import solve_package as solve_quantitative
from .rollout import ShadowRollout
from .study import describe
from .validation import fields, text

#: 双原料定量试批接口的路径前缀别名，便于不同调用方接入。
QUANT_PREFIXES = ('quantitative', 'quantmix', 'dual_mix', 'dual-mix', 'quant')


class Workbench:
    def __init__(self, store):
        self.store = store

    def get(self, parts):
        if parts == ['example']:
            return example_bundle()
        if len(parts) >= 1 and parts[0] in QUANT_PREFIXES:
            return self._quantitative_get(parts)
        if parts == ['studies']:
            return [dict(id=identifier, name=bundle['name'])
                    for identifier, bundle in self.store.summaries('study')]
        match parts:
            case ['studies', identifier]:
                return self.study(identifier)
            case ['studies', study, 'rollouts', rollout_id]:
                return ShadowRollout(self.store).inspect(study, rollout_id)
            case ['releases', identifier]:
                return release.receipt(self.store, identifier)
            case _:
                raise MissingArtifact('没有对应的接口')

    def study(self, identifier):
        bundle = self.store.read('study', identifier)
        return describe(identifier, bundle, registry.list_candidates(self.store, identifier))

    def _quantitative_get(self, parts):
        # /api/quantitative/example 提供完整可导入的双原料定量演示包；
        # /api/quantitative/spec 返回契约说明；裸前缀返回同一契约摘要。
        action = parts[1] if len(parts) > 1 else 'spec'
        if action == 'example':
            return quantitative_example()
        if action in ('spec', 'schema', 'contract'):
            return {
                'version': 1,
                'kind': 'dual_material_quantitative',
                'endpoints': {
                    'GET /api/quantitative/example': '内置确定性双原料定量演示包',
                    'POST /api/quantitative/evaluate': '提交定量试批包，返回参考谱、偏差限额、逐片端点与整批判定',
                },
                'input': 'bands + training(已知质量比例) + calibration(独立校准片) + production(质量/光谱/限额) + requisition(整批领料比例范围)',
                'tolerance': {'endpoints_and_references_abs': 1e-8},
                'rules': [
                    '训练比例恒定导致秩不足时明确声明参考谱不可识别',
                    '偏差限额=各仪器各波段独立校准片最大绝对偏差，缺校准不得判达标',
                    '上界<=单片限额为达标，下界>限额为超限，其余待复核',
                    '区分无解试片与单片可行但整批不相容；整批无解不出具单片达标结论',
                    '结果按片编号归集，试片顺序与等价质量单位不改变结果',
                ],
                'aliases': ['/api/quantmix/evaluate', '/api/dual_mix/evaluate',
                            '/api/dual-mix/evaluate', '/api/quant/evaluate'],
            }
        raise MissingArtifact('没有对应的双原料定量接口')

    def post(self, parts, body):
        if len(parts) >= 1 and parts[0] in QUANT_PREFIXES:
            return self._quantitative_post(parts, body)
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
                fields(body, ('incumbent', 'candidate', 'stages'))
                return ShadowRollout(self.store).create(study, body['incumbent'], body['candidate'], body['stages'])
            case 'releases':
                fields(body, ('calibration_id', 'policy'))
                return release.seal(self.store, study, bundle, body['calibration_id'], body['policy'])
            case _:
                raise MissingArtifact('没有对应的接口')

    def _quantitative_post(self, parts, body):
        action = parts[1] if len(parts) > 1 else 'evaluate'
        if action in ('evaluate', 'solve', 'analyze', 'batch', 'report'):
            return solve_quantitative(body)
        if action == 'example':
            return quantitative_example()
        raise MissingArtifact('没有对应的双原料定量接口')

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
