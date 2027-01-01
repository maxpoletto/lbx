"""A disposable byte-limited cache shared by local server workers."""

import logging
import sqlite3
from contextlib import closing, contextmanager

from .util import LBXError

logger = logging.getLogger(__name__)


class DiskCache:
    @staticmethod
    @contextmanager
    def _existing(path, mode):
        if path.is_symlink():
            raise LBXError(f"Cannot audit a symlinked image cache: {path}")
        uri = f"{path.resolve().as_uri()}?mode={mode}"
        try:
            with closing(sqlite3.connect(uri, uri=True)) as db, db:
                yield db
        except sqlite3.Error as exc:
            raise LBXError(f"Cannot audit image cache {path}: {exc}") from exc

    @classmethod
    def entries(cls, path):
        """Inspect the LRU without changing recency, imposing a budget or reading image data."""
        if path.exists():
            with cls._existing(path, "ro") as db:
                yield from db.execute("SELECT key,size FROM recent")

    @classmethod
    def discard(cls, path, keys):
        with cls._existing(path, "rw") as db:
            db.executemany("DELETE FROM images WHERE key=?", ((key,) for key in keys))
            db.executemany("DELETE FROM recent WHERE key=?", ((key,) for key in keys))

    def __init__(self, path, budget):
        self.path = path
        self.budget = budget
        if not budget and not path.exists():
            return
        with self._connect() as db:
            # Keep recency separate so a hit need not rewrite a large BLOB.
            db.executescript("""
                PRAGMA auto_vacuum=FULL;
                CREATE TABLE IF NOT EXISTS images (key TEXT PRIMARY KEY, data BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS recent (
                    seq INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL, size INTEGER NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            self._trim(db)

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA synchronous=NORMAL")
            yield db

    def _trim(self, db):
        used = db.execute("SELECT COALESCE(SUM(size),0) FROM recent").fetchone()[0]
        while used > self.budget:
            key, size = db.execute("SELECT key,size FROM recent ORDER BY seq LIMIT 1").fetchone()
            db.execute("DELETE FROM images WHERE key=?", (key,))
            db.execute("DELETE FROM recent WHERE key=?", (key,))
            used -= size

    def get(self, key):
        if not self.budget:
            return None
        try:
            with self._connect() as db:
                hit = db.execute("UPDATE recent SET seq=(SELECT MAX(seq)+1 FROM recent) WHERE key=?", (key,))
                if hit.rowcount:
                    return db.execute("SELECT data FROM images WHERE key=?", (key,)).fetchone()[0]
        except sqlite3.Error as exc:
            logger.warning("Skipping local cache read: %s", exc)
        return None

    def put(self, key, data):
        if not self.budget or len(data) > self.budget:
            return
        try:
            with self._connect() as db:
                db.execute("INSERT OR REPLACE INTO images VALUES (?,?)", (key, data))
                db.execute("INSERT OR REPLACE INTO recent(key,size) VALUES (?,?)", (key, len(data)))
                self._trim(db)
        except sqlite3.Error as exc:
            logger.warning("Skipping local cache write: %s", exc)
