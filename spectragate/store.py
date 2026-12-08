import sqlite3
from contextlib import closing
from pathlib import Path

from .codec import decode, encode
from .documents import artifact_id
from .errors import MissingArtifact


class ArtifactStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('''CREATE TABLE IF NOT EXISTS spectragate_artifact (
                          id TEXT PRIMARY KEY, kind TEXT NOT NULL,
                          study TEXT NOT NULL, body BLOB NOT NULL, summary BLOB NOT NULL)''')
            db.execute('CREATE INDEX IF NOT EXISTS spectragate_by_study ON spectragate_artifact(study, kind)')

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def save(self, kind, document, summary, study=None):
        identifier = artifact_id(kind, document)
        with closing(self.connect()) as db, db:
            db.execute('INSERT OR IGNORE INTO spectragate_artifact VALUES (?, ?, ?, ?, ?)',
                       (identifier, kind, study or identifier, encode(document), encode(summary)))
        return identifier

    def read(self, kind, identifier, study=None):
        with closing(self.connect()) as db:
            row = db.execute('SELECT study, body FROM spectragate_artifact WHERE id = ? AND kind = ?',
                             (identifier, kind)).fetchone()
        if row is None or (study is not None and row[0] != study):
            raise MissingArtifact('找不到对应试批或产物')
        return decode(row[1])

    def summaries(self, kind, study=None, limit=100):
        query = 'SELECT id, summary FROM spectragate_artifact WHERE kind = ?'
        args = (kind,)
        if study is not None:
            query += ' AND study = ?'
            args += (study,)
        query += ' ORDER BY rowid DESC LIMIT ?'
        with closing(self.connect()) as db:
            rows = db.execute(query, (*args, limit)).fetchall()
        return [(identifier, decode(payload)) for identifier, payload in rows]
