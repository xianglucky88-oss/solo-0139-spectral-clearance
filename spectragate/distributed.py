"""多工位分布式试验的顶层别名入口。

实现位于 :mod:`spectragate.federation`；本模块把最常用的名称放在
``spectragate.distributed`` 下，便于测试与编排脚本以稳定路径引用。
"""
from .federation import (DEFAULT_POLICY, PROBABILITY_TOLERANCE, Coordinator,
                         DistributedOutcome, FederationAPI, HttpStationLink,
                         InProcessLink, SealedArtifact, StationNode,
                         make_station_server, run_distributed_trial,
                         serve_station)
from .federation.coordinator import (CoverageShortfall, FederationState,
                                      StationError, StationUnavailable)

__all__ = ['Coordinator', 'StationNode', 'SealedArtifact', 'FederationAPI',
           'HttpStationLink', 'InProcessLink', 'FederationState', 'StationError',
           'StationUnavailable', 'CoverageShortfall', 'DistributedOutcome',
           'run_distributed_trial', 'make_station_server', 'serve_station',
           'DEFAULT_POLICY', 'PROBABILITY_TOLERANCE']
