"""谱阈放行 · 多工位联邦试验。

让训练、校准（同一仪器的校准样本可分散在多个工位）与试批光谱各自留在
工位本地，由工作台协调完成同一场试验；聚合结果与集中配置的对照结果在
材质概率上误差不超过 1e-8，预测集合、复核去向与放行状态一致。放行后
工位可用本地封存件离线判定新采光谱。

主要入口：

* :class:`Coordinator` —— 登记工位、创建/运行试验、封存与取回回执；
* :class:`StationNode` —— 工位本地数据与阶段计算；
* :class:`SealedArtifact` —— 可复制到工位的封存件与离线分类；
* :func:`run_distributed_trial` —— 进程内一键跑通并与集中对照比较。
"""
from ..store import ArtifactStore
from .aggregation import assemble_report, merge_calibration  # noqa: F401
from .api import FederationAPI  # noqa: F401
from .coordinator import (Coordinator, CoverageShortfall, FederationState,  # noqa: F401
                           StationError, StationUnavailable)
from .http_link import HttpStationLink, make_station_server, serve_station  # noqa: F401
from .manifest import (assignment_by_rule, build_manifest, load_fragment,  # noqa: F401
                       load_bundle_file, partition_bundle, write_fragment)
from .seal import SealedArtifact, classify_with_seal_file  # noqa: F401
from .station import InProcessLink, StationNode  # noqa: F401

DEFAULT_POLICY = dict(min_coverage=.8, max_review_rate=.55,
                      min_automatic_accuracy=.8, min_rows=12)
PROBABILITY_TOLERANCE = 1e-8


def run_distributed_trial(bundle, station_rows, *, shrinkage=.35, alpha=.12,
                          policy=None, name='多工位材料同场试验', store=None):
    """进程内一键联邦试验，并与同一数据/配置的集中结果对照。

    ``station_rows`` 是 ``{工位编号: [本地样本行, ...]}``；原始行只存在于
    这些工位对象中。返回包含联邦视图、封存回执、集中对照报告与误差指标的
    :class:`DistributedOutcome`。
    """
    from ..assessment import evaluate as centralized_evaluate
    from ..fitting import fit_model
    from ..calibration import calibrate as centralized_calibrate

    policy = dict(DEFAULT_POLICY if policy is None else policy)
    coordinator = _temp_coordinator() if store is None else Coordinator(store)
    nodes = {}
    for station_id, rows in station_rows.items():
        node = StationNode(station_id, station_id, bundle['bands'], rows)
        nodes[station_id] = node
        coordinator.register_station(node)
    trial = coordinator.create_trial(name, list(station_rows.keys()), shrinkage, alpha, policy,
                                    bands=bundle['bands'])
    view = coordinator.run_trial(trial['id'])
    receipt = coordinator.seal_trial(trial['id'])
    view = coordinator.get_trial(trial['id'])
    seal = SealedArtifact(receipt)

    control_model = fit_model('control', bundle, shrinkage)
    control_cal = centralized_calibrate('control', bundle, 'control-model', control_model, alpha)
    control = centralized_evaluate(bundle, control_model, control_cal)
    control_probs = {item['id']: item['probabilities'] for item in control['samples']}
    control_route = {item['id']: (item['route'], tuple(item['labels']), item['automatic_label'])
                     for item in control['samples']}

    max_error = 0.0
    route_mismatches = []
    for item in view['report']['samples']:
        expected = control_probs[item['id']]
        for label, probability in item['probabilities'].items():
            max_error = max(max_error, abs(probability - expected[label]))
        actual_route = (item['route'], tuple(item['labels']), item['automatic_label'])
        if actual_route != control_route[item['id']]:
            route_mismatches.append({'id': item['id'], 'distributed': actual_route,
                                     'centralized': control_route[item['id']]})

    from ..qualification import qualify
    control_gate = qualify(control, policy)
    return DistributedOutcome(coordinator=coordinator, trial=view, receipt=receipt, seal=seal,
                              control=control, control_gate=control_gate,
                              max_prob_abs_error=max_error, route_mismatches=route_mismatches,
                              probability_within_tolerance=max_error <= PROBABILITY_TOLERANCE,
                              release_status_consistent=(view['status'] == 'sealed'
                                                         and receipt['qualification']['passed']
                                                         == control_gate['passed']))


def _temp_coordinator():
    import tempfile
    from pathlib import Path
    directory = Path(tempfile.mkdtemp(prefix='spectragate-fed-'))
    return Coordinator(ArtifactStore(directory / 'federation.sqlite3'))


class DistributedOutcome:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

    def assert_acceptance(self, tolerance=PROBABILITY_TOLERANCE):
        assert self.max_prob_abs_error <= tolerance, self.max_prob_abs_error
        assert not self.route_mismatches, self.route_mismatches
        assert self.release_status_consistent
        return True
