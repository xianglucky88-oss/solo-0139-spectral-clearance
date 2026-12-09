"""工位节点：原始光谱的本地保管者与联邦计算执行者。

一个 ``StationNode`` 持有本工位的光谱行（从本地分片目录/文件加载，或由
测试与编排程序直接注入）。协调端通过 :class:`StationLink` 调用它的阶段
方法；所有跨边界消息只含统计量、分数与预测结果。
"""
import json
from pathlib import Path

from . import aggregation
from .manifest import build_manifest, load_fragment


class StationNode:
    def __init__(self, station_id, name, bands, rows, data_dir=None):
        self.station_id = station_id
        self.name = name or station_id
        self.bands = list(bands)
        self.rows = list(rows)
        self.data_dir = Path(data_dir) if data_dir else None

    # -- 本地装载 -----------------------------------------------------------

    @classmethod
    def from_fragment(cls, path, data_dir=None):
        station_id, name, bands, rows = load_fragment(path)
        return cls(station_id, name, bands, rows, data_dir or Path(path).parent)

    @classmethod
    def from_directory(cls, directory):
        """加载工位目录下的全部 ``*.json`` 分片与可选 ``station.json``。

        ``seals/`` 子目录存放已安装的封存件，不作为光谱分片。
        """
        directory = Path(directory)
        config = {}
        config_path = directory / 'station.json'
        if config_path.is_file():
            config = json.loads(config_path.read_text(encoding='utf-8'))
        fragments = [path for path in sorted(directory.glob('*.json'))
                     if path.name != 'station.json']
        if not fragments:
            raise FileNotFoundError(f'工位目录 {directory} 下没有光谱分片')
        merged_rows, bands, station_id, name = [], None, None, None
        for path in fragments:
            sid, fname, fbands, rows = load_fragment(path)
            if bands is not None and fbands != bands:
                raise ValueError(f'工位 {directory} 的分片波长网格不一致')
            bands = fbands
            station_id = station_id or sid
            name = name or fname
            merged_rows.extend(rows)
        station_id = config.get('station_id', station_id or directory.name)
        name = config.get('name', name or station_id)
        return cls(station_id, name, bands, merged_rows, data_dir=directory)

    # -- 对协调端暴露的清单（无原始数值） -----------------------------------

    def info(self):
        return {'station_id': self.station_id, 'name': self.name, 'bands': self.bands,
                'manifest': build_manifest(self.rows)}

    def manifest(self):
        return build_manifest(self.rows)

    # -- 联邦试验各阶段（在本地原始光谱上执行） ------------------------------

    def train_raw_stats(self, trial_id=None):
        return aggregation.train_raw_stats(self.station_id, self.rows, len(self.bands))

    def train_scale_deviations(self, trial_id, centers):
        return aggregation.train_scale_deviations(self.station_id, self.rows, centers)

    def train_class_sums(self, trial_id, scaler):
        return aggregation.train_class_sums(self.station_id, self.rows, scaler)

    def train_class_deviations(self, trial_id, scaler, centers):
        return aggregation.train_class_deviations(self.station_id, self.rows, scaler, centers)

    def calibration_scores(self, trial_id, model):
        return aggregation.calibration_scores(self.station_id, self.rows, model)

    def trial_predictions(self, trial_id, model, calibration):
        return aggregation.trial_predictions(self.station_id, self.rows, model, calibration)

    # -- 封存件本地安装与离线判定 -------------------------------------------

    def install_seal(self, document):
        if self.data_dir is None:
            raise ValueError('工位没有本地数据目录，无法安装封存件')
        seals_dir = self.data_dir / 'seals'
        seals_dir.mkdir(parents=True, exist_ok=True)
        seal_id = document.get('id') or document.get('seal_id')
        if not seal_id or any(ch not in 'abcdefghijklmnopqrstuvwxyz0123456789-' for ch in seal_id):
            from ..documents import artifact_id
            seal_id = artifact_id('release', {k: v for k, v in document.items() if k != 'id'})
        path = seals_dir / f'{seal_id}.json'
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False),
                        encoding='utf-8')
        return {'seal_id': seal_id, 'path': str(path)}

    def installed_seals(self):
        seals_dir = (self.data_dir / 'seals') if self.data_dir else None
        if not seals_dir or not seals_dir.is_dir():
            return []
        return [path.stem for path in sorted(seals_dir.glob('*.json'))]

    def classify_local(self, seal_id, spectrum):
        from .seal import SealedArtifact
        path = self.data_dir / 'seals' / f'{seal_id}.json'
        if not path.is_file():
            from ..errors import MissingArtifact
            raise MissingArtifact(f'工位本地没有封存件 {seal_id}')
        return SealedArtifact.load(path).classify(spectrum)


class InProcessLink:
    """让协调端在同一进程内直接驱动 :class:`StationNode`（测试与单机编排用）。"""

    def __init__(self, node):
        self.node = node
        self.station_id = node.station_id
        self.base_url = None

    def info(self):
        return self.node.info()

    def fetch_manifest(self):
        return self.node.manifest()

    def train_raw_stats(self, trial_id):
        return self.node.train_raw_stats(trial_id)

    def train_scale_deviations(self, trial_id, centers):
        return self.node.train_scale_deviations(trial_id, centers)

    def train_class_sums(self, trial_id, scaler):
        return self.node.train_class_sums(trial_id, scaler)

    def train_class_deviations(self, trial_id, scaler, centers):
        return self.node.train_class_deviations(trial_id, scaler, centers)

    def calibration_scores(self, trial_id, model):
        return self.node.calibration_scores(trial_id, model)

    def trial_predictions(self, trial_id, model, calibration):
        return self.node.trial_predictions(trial_id, model, calibration)
