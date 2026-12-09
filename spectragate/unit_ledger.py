from contextlib import closing

from .codec import decode, encode
from .errors import InputError, MissingArtifact
from .units import UNITS, canonical, parse_reading, read_unit, unit_status


class UnitLedger:
    """Persisted per-spectrum unit confirmations applied over immutable studies."""

    def __init__(self, store):
        self.store = store
        with closing(store.connect()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS spectragate_unit_confirmation (
                          study TEXT NOT NULL, sample_id TEXT NOT NULL,
                          unit TEXT NOT NULL, raw_values BLOB NOT NULL,
                          PRIMARY KEY(study, sample_id))''')

    def fetch(self, study):
        with closing(self.store.connect()) as db:
            rows = db.execute('SELECT sample_id, unit, raw_values FROM spectragate_unit_confirmation WHERE study=?',
                              (study,)).fetchall()
        return {sample_id: {'unit': unit, 'raw_values': decode(raw_values)}
                for sample_id, unit, raw_values in rows}

    def confirm(self, study, bundle, sample_id, unit):
        if type(sample_id) is not str or not sample_id.strip():
            raise InputError('样本编号必须为非空字符串')
        unit = read_unit(unit, '读数单位')
        if unit not in UNITS:
            raise InputError('确认读数单位必须为 decimal（小数）或 percent（百分数）')
        target = next((row for row in bundle['samples'] if row['id'] == sample_id), None)
        if target is None:
            raise MissingArtifact('该试批中不存在对应样本')
        if target['unit'] is not None:
            raise InputError('该光谱的读数单位已经声明，无需确认')
        _, numbers, spellings = _read_raw(target['raw_values'])
        if unit == 'decimal' and any(spellings):
            raise InputError('声明为小数单位的光谱不能使用百分号写法')
        canonical_values = [canonical(number, unit) for number in numbers]
        with closing(self.store.connect()) as db, db:
            cursor = db.execute('INSERT OR IGNORE INTO spectragate_unit_confirmation VALUES (?, ?, ?, ?)',
                                (study, sample_id, unit, encode(target['raw_values'])))
            inserted = cursor.rowcount == 1
        if not inserted:
            raise InputError('该光谱的读数单位已经确认，不能重复确认')
        return dict(study_id=study, sample_id=sample_id, unit=unit, status='confirmed',
                    raw_values=target['raw_values'], values=canonical_values)

    def load_bundle(self, study):
        bundle = self.store.read('study', study)
        confirmed = self.fetch(study)
        if not confirmed:
            return bundle
        rows = []
        for row in bundle['samples']:
            entry = confirmed.get(row['id'])
            if entry is None:
                rows.append(row)
                continue
            updated = dict(row)
            updated['unit'] = entry['unit']
            _, numbers, _ = _read_raw(entry['raw_values'])
            updated['values'] = [canonical(number, entry['unit']) for number in numbers]
            rows.append(updated)
        return {**bundle, 'samples': rows}

    def samples(self, study):
        bundle = self.load_bundle(study)
        return [dict(id=row['id'], specimen=row['specimen'], instrument=row['instrument'],
                     split=row['split'], label=row['label'], unit=row['unit'],
                     status=unit_status(row['unit']), raw_values=row['raw_values'],
                     values=row['values'], bands=bundle['bands']) for row in bundle['samples']]


def _read_raw(raw_values):
    tokens, numbers, spellings = [], [], []
    for token in raw_values:
        kept, number, spelled_percent = parse_reading(token)
        tokens.append(kept)
        numbers.append(number)
        spellings.append(spelled_percent)
    return tokens, numbers, spellings
