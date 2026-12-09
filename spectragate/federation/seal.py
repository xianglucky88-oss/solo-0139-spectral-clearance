"""封存件（放行回执）与工位离线判定。

封存件是一份自包含 JSON：模型参数、合并校准阈值、政策、门禁证据与工位
来源清单都在里面。工位把它复制到本地后，即使工作台与其他工位全部离线，
也能用 :meth:`SealedArtifact.classify` 对本地新采光谱执行同一条
``predict`` 判定链路，得到与封存时一致的材质概率、预测集合与复核去向。
"""
import json
from pathlib import Path

from ..documents import artifact_id
from ..errors import InputError
from ..prediction import predict
from ..validation import real


class SealedArtifact:
    def __init__(self, document):
        if type(document) is not dict or 'model' not in document or 'calibration' not in document:
            raise InputError('封存件缺少模型或校准证据')
        self.document = document
        self.seal_id = document.get('id') or document.get('seal_id') or artifact_id(
            'release', {key: value for key, value in document.items() if key != 'id'})
        self.model = document['model']
        self.calibration = document['calibration']
        federation = document.get('federation') or {}
        self.bands = federation.get('bands') or self.model.get('bands')

    @classmethod
    def load(cls, path):
        return cls(json.loads(Path(path).read_text(encoding='utf-8')))

    def save(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.document, ensure_ascii=False, indent=2, allow_nan=False),
                        encoding='utf-8')
        return path

    def classify(self, spectrum):
        """对一条本地新采光谱判定，返回与线上评估同形的预测记录。"""
        if type(spectrum) is not dict or 'values' not in spectrum:
            raise InputError('新光谱需要 values 反射向量')
        values = [real(value, '波段反射值', -1_000_000, 1_000_000) for value in spectrum['values']]
        band_count = len(self.model['scaler']['centers'])
        if len(values) != band_count:
            raise InputError(f'反射向量长度 {len(values)} 与封存网格 {band_count} 不一致')
        bands = spectrum.get('bands')
        if bands is not None and self.bands is not None and list(bands) != list(self.bands):
            raise InputError('新光谱波长网格与封存件不一致')
        instrument = spectrum.get('instrument')
        if not instrument or type(instrument) is not str:
            raise InputError('新光谱需要 instrument 仪器编号')
        sample_id = str(spectrum.get('id') or spectrum.get('sample_id') or 'local-new-spectrum')
        row = {
            'id': sample_id,
            'specimen': str(spectrum.get('specimen') or sample_id),
            'instrument': instrument,
            'label': spectrum.get('label'),
            'split': spectrum.get('split', 'trial'),
            'acquired': int(spectrum.get('acquired', 0) or 0),
            'revealed': int(spectrum.get('revealed', 0) or 0),
            'values': values,
        }
        prediction = predict(self.model, self.calibration, row)
        prediction['seal_id'] = self.seal_id
        prediction['offline'] = True
        return prediction

    def classify_file(self, spectrum_path):
        return self.classify(json.loads(Path(spectrum_path).read_text(encoding='utf-8')))


def classify_with_seal_file(seal_path, spectrum_path):
    return SealedArtifact.load(seal_path).classify_file(spectrum_path)
