"""工作台 ``/api/federation/*`` 路由：多工位试验的协调入口。"""
from ..errors import MissingArtifact
from ..store import ArtifactStore
from .coordinator import Coordinator


class FederationAPI:
    def __init__(self, store):
        self.coordinator = Coordinator(store)

    def handle_get(self, parts):
        if not parts:
            return {'service': 'spectragate-federation',
                    'endpoints': ['GET stations', 'GET stations/{id}', 'GET trials',
                                  'GET trials/{id}', 'GET trials/{id}/seal', 'GET seals/{id}']}
        if parts == ['stations']:
            return {'stations': self.coordinator.list_stations()}
        if len(parts) == 2 and parts[0] == 'stations':
            return self.coordinator.get_station(parts[1])
        if parts == ['trials']:
            return {'trials': self.coordinator.list_trials()}
        if len(parts) == 2 and parts[0] == 'trials':
            return self.coordinator.get_trial(parts[1])
        if len(parts) == 3 and parts[0] == 'trials' and parts[2] == 'seal':
            return self.coordinator.trial_seal(parts[1])
        if len(parts) == 2 and parts[0] == 'seals':
            return self.coordinator.get_seal(parts[1])
        raise MissingArtifact('没有对应的多工位接口')

    def handle_post(self, parts, body):
        if parts == ['stations']:
            from ..validation import fields
            fields(body, ('base_url',), ('name', 'station_id'))
            return self.coordinator.register_remote(
                body['base_url'], name=body.get('name'), station_id=body.get('station_id'))
        if parts == ['trials']:
            from ..validation import fields
            fields(body, ('station_ids', 'shrinkage', 'alpha', 'policy'), ('name', 'bands'))
            return self.coordinator.create_trial(
                body.get('name', '多工位材料同场试验'), body['station_ids'],
                body['shrinkage'], body['alpha'], body['policy'], bands=body.get('bands'))
        if len(parts) == 3 and parts[0] == 'trials' and parts[2] == 'run':
            return self.coordinator.run_trial(parts[1])
        if len(parts) == 3 and parts[0] == 'trials' and parts[2] == 'seal':
            policy = body.get('policy') if isinstance(body, dict) else None
            return self.coordinator.seal_trial(parts[1], policy=policy)
        raise MissingArtifact('没有对应的多工位接口')


def make_federation_api(database):
    """供独立脚本快速起一个仅含协调能力的存储。"""
    return FederationAPI(ArtifactStore(database))
