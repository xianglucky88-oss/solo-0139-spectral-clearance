from contextlib import closing

from .codec import decode, encode
from .errors import InputError, MissingArtifact


class RolloutConflict(InputError):
    """The rollout advanced since the caller read the prior revision."""


class RolloutState:
    def __init__(self, artifacts):
        self.artifacts = artifacts
        with closing(artifacts.connect()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS spectragate_rollout_event (
                          rollout TEXT NOT NULL, revision INTEGER NOT NULL,
                          study TEXT NOT NULL, body BLOB NOT NULL,
                          PRIMARY KEY(rollout, revision))''')

    def read(self, study, rollout, revision=None):
        with closing(self.artifacts.connect()) as db:
            if revision is None:
                row = db.execute('SELECT body FROM spectragate_rollout_event WHERE rollout=? AND study=? '
                                 'ORDER BY revision DESC LIMIT 1', (rollout, study)).fetchone()
            else:
                row = db.execute('SELECT body FROM spectragate_rollout_event WHERE rollout=? AND study=? AND revision=?',
                                 (rollout, study, revision)).fetchone()
        if row is None:
            raise MissingArtifact('找不到该灰度计划或观测记录')
        return decode(row[0])

    def history(self, study, rollout):
        with closing(self.artifacts.connect()) as db:
            rows = db.execute('SELECT body FROM spectragate_rollout_event WHERE rollout=? AND study=? ORDER BY revision',
                              (rollout, study)).fetchall()
        if not rows:
            raise MissingArtifact('找不到该灰度计划')
        return [decode(row[0]) for row in rows]

    def create(self, document):
        with closing(self.artifacts.connect()) as db, db:
            db.execute('INSERT OR IGNORE INTO spectragate_rollout_event VALUES (?, 0, ?, ?)',
                       (document['id'], document['study_id'], encode(document)))
        return self.read(document['study_id'], document['id'])

    def publish(self, previous, document):
        with closing(self.artifacts.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            latest = db.execute('SELECT MAX(revision) FROM spectragate_rollout_event WHERE rollout=? AND study=?',
                                (previous['id'], previous['study_id'])).fetchone()[0]
            if latest != previous['revision']:
                raise RolloutConflict('灰度计划已更新，请重新读取观测记录')
            db.execute('INSERT INTO spectragate_rollout_event VALUES (?, ?, ?, ?)',
                       (document['id'], document['revision'], document['study_id'], encode(document)))
        return document
