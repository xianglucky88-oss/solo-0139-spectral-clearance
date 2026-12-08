from collections import Counter

from .errors import InputError

PARTITIONS = ('train', 'calibration', 'trial')


def validate_partition(rows):
    by_specimen = {}
    seen_rows = set()
    for row in rows:
        sample = row['id']
        specimen = row['specimen']
        split = row['split']
        if sample in seen_rows:
            raise InputError(f'样本编号重复：{sample}')
        if split not in PARTITIONS:
            raise InputError(f'未知数据分区：{split}')
        previous = by_specimen.setdefault(specimen, (split, row['label']))
        if previous != (split, row['label']):
            raise InputError(f'标本跨越分区或标签不一致：{specimen}')
        seen_rows.add(sample)

    counts = Counter(row['split'] for row in rows)
    if any(counts[p] == 0 for p in PARTITIONS):
        raise InputError('需要训练、校准和试批三个非空分区')
    labels = Counter(row['label'] for row in in_split(rows, 'train'))
    if not 2 <= len(labels) <= 16 or min(labels.values()) < 2:
        raise InputError('训练分区需要 2 至 16 类，每类至少两次观测')
    if any(row['label'] not in labels for row in rows):
        raise InputError('校准及试批真值类别必须出现在训练分区')


def in_split(rows, name):
    return [row for row in rows if row['split'] == name]
