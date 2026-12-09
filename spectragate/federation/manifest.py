"""工位数据清单与本地分片。

原始反射光谱只保存在工位本地的分片文件或 ``StationNode.rows`` 中；协调端
只能看到样本描述符（编号、标本、仪器、分区、时刻与数值摘要），永远收不到
``values``。
"""
import json
from hashlib import sha256
from pathlib import Path

from ..codec import encode
from ..imports import read_bundle
from ..sample_set import read_bands, read_sample
from ..validation import text

FRAGMENT_VERSION = 1


def value_digest(values):
    """对一条光谱的反射向量做内容摘要（不含原始数值传输）。"""
    return sha256(encode(list(values))).hexdigest()


def sample_descriptor(row):
    return {
        'id': row['id'],
        'specimen': row['specimen'],
        'instrument': row['instrument'],
        'label': row['label'],
        'split': row['split'],
        'acquired': row['acquired'],
        'revealed': row['revealed'],
        'bands': len(row['values']),
        'value_digest': value_digest(row['values']),
    }


def build_manifest(rows):
    """返回按样本编号排序的、不含原始光谱的工位清单。"""
    return sorted((sample_descriptor(row) for row in rows), key=lambda item: item['id'])


def manifest_digest(manifest):
    return sha256(encode(manifest)).hexdigest()


def manifest_counts(manifest):
    counts = {'train': 0, 'calibration': 0, 'trial': 0}
    instruments = {}
    for item in manifest:
        counts[item['split']] = counts.get(item['split'], 0) + 1
        instruments[item['instrument']] = instruments.get(item['instrument'], 0) + 1
    return {'splits': counts, 'instruments': instruments, 'samples': len(manifest)}


def write_fragment(path, station_id, name, bands, rows):
    """把一个工位持有的原始光谱分片写入本地 JSON 文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {'version': FRAGMENT_VERSION, 'station_id': station_id, 'name': name,
                'bands': list(bands), 'samples': list(rows)}
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding='utf-8')
    return path


def load_fragment(path):
    """读取并按产品契约校验一个工位分片，返回 (station_id, name, bands, rows)。"""
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if type(data) is not dict or data.get('version') != FRAGMENT_VERSION:
        raise ValueError(f'工位分片版本不受支持：{path}')
    station_id = text(data['station_id'], '工位编号')
    name = text(data.get('name', station_id), '工位名称')
    bands = read_bands(data['bands'])
    if type(data['samples']) is not list:
        raise ValueError('工位分片需要 samples 列表')
    rows = sorted((read_sample(row, bands) for row in data['samples']), key=lambda row: row['id'])
    return station_id, name, bands, rows


def partition_bundle(bundle, assignment):
    """把完整试验包按 ``{样本 id: 工位编号}`` 拆成工位本地行集合。

    用于构造“集中对照”之外的分布式现场；拆分后每个工位只拿到自己的行。
    """
    fragments = {}
    for row in bundle['samples']:
        station_id = assignment[row['id']]
        fragments.setdefault(station_id, []).append(row)
    return fragments


def assignment_by_rule(bundle, rules):
    """按规则函数生成分配表。

    rules 为 ``[(predicate(row), station_id)]``，第一条命中生效；未命中抛错，
    避免有光谱被遗漏而破坏“同一场试验”的完整性。
    """
    assignment = {}
    for row in bundle['samples']:
        for predicate, station_id in rules:
            if predicate(row):
                assignment[row['id']] = station_id
                break
        else:
            raise KeyError(f'样本 {row["id"]} 没有分配到任何工位')
    return assignment


def load_bundle_file(path):
    """读取一个完整光谱包（仅用于集中对照或演示构造）。"""
    return read_bundle(json.loads(Path(path).read_text(encoding='utf-8')))
