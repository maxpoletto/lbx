import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .images import inspect_image, source_key
from .library import SORTS, validate_featured_tags, validate_grid, validate_upload_mode
from .util import LBXError, all_text, canonical, clean_path, digest

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS state (
 id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL DEFAULT 0,
 snapshot_hash TEXT, identity TEXT, site TEXT NOT NULL DEFAULT '{}',
 session_secret TEXT NOT NULL, synced_at REAL
);
CREATE TABLE IF NOT EXISTS nodes (
 path TEXT PRIMARY KEY, parent TEXT, kind TEXT NOT NULL CHECK(kind IN ('folder','album')),
 title TEXT NOT NULL, description TEXT NOT NULL, tags TEXT NOT NULL, acl TEXT NOT NULL,
 enabled INTEGER NOT NULL, sort_order TEXT NOT NULL, cover TEXT, manifest_hash TEXT NOT NULL,
 grid TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS nodes_parent ON nodes(parent);
CREATE TABLE IF NOT EXISTS aliases (
 alias TEXT PRIMARY KEY, path TEXT NOT NULL REFERENCES nodes(path) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS sources (
 hash TEXT PRIMARY KEY, public_id TEXT UNIQUE, byte_size INTEGER NOT NULL, metadata TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS display_sources (
 master_hash TEXT NOT NULL, max_size INTEGER NOT NULL,
 source_hash TEXT NOT NULL REFERENCES sources(hash),
 PRIMARY KEY(master_hash, max_size)
);
CREATE TABLE IF NOT EXISTS media (
 id INTEGER PRIMARY KEY, album TEXT NOT NULL REFERENCES nodes(path) ON DELETE CASCADE,
 filename TEXT NOT NULL, source_hash TEXT NOT NULL REFERENCES sources(hash),
 mtime REAL NOT NULL, title TEXT NOT NULL, caption TEXT NOT NULL, tags TEXT NOT NULL,
 search_text TEXT NOT NULL, UNIQUE(album, filename)
);
CREATE INDEX IF NOT EXISTS media_source ON media(source_hash);
CREATE VIRTUAL TABLE IF NOT EXISTS media_fts USING fts5(search_text, content='media', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS media_ai AFTER INSERT ON media BEGIN
 INSERT INTO media_fts(rowid,search_text) VALUES(new.id,new.search_text);
END;
CREATE TRIGGER IF NOT EXISTS media_ad AFTER DELETE ON media BEGIN
 INSERT INTO media_fts(media_fts,rowid,search_text) VALUES('delete',old.id,old.search_text);
END;
CREATE TRIGGER IF NOT EXISTS media_au AFTER UPDATE ON media BEGIN
 INSERT INTO media_fts(media_fts,rowid,search_text) VALUES('delete',old.id,old.search_text);
 INSERT INTO media_fts(rowid,search_text) VALUES(new.id,new.search_text);
END;
CREATE TABLE IF NOT EXISTS access_keys (
 label TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, expires_at REAL
);
"""


class Conflict(LBXError):
    pass


def public_id(secret, source_hash):
    value = hmac.new(bytes.fromhex(secret), bytes.fromhex(source_hash), hashlib.sha256).digest()[:18]
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def allowed_sql(alias="n"):
    return f"""{alias}.enabled = 1 AND NOT EXISTS (
        SELECT 1 FROM json_each({alias}.acl) AS requirement
        WHERE NOT EXISTS (SELECT 1 FROM json_each(requirement.value) AS label
                          WHERE label.value IN (SELECT value FROM json_each(?))))"""


def can_view(node, labels):
    return node["enabled"] and all(set(group) & set(labels) for group in json.loads(node["acl"]))


def validate_snapshot(snapshot):
    try:
        identity = snapshot["identity"]
        if not re.fullmatch(r"[0-9a-f]{32}", identity["site_id"]) or not re.fullmatch(r"[0-9a-f]{64}", identity["secret"]):
            raise LBXError("Invalid collection identity")
        nodes = snapshot["nodes"]
        paths = {n["path"]: n for n in nodes}
        if len(paths) != len(nodes) or "" not in paths or paths[""]["kind"] != "folder":
            raise LBXError("Snapshot requires unique paths and a root folder")
        labels = {k["label"] for k in snapshot["access"]}
        hashes = set()
        for key in snapshot["access"]:
            if not isinstance(key["label"], str) or not re.fullmatch(r"[0-9a-f]{64}", key["token_hash"]):
                raise LBXError("Invalid access key")
            if key["token_hash"] in hashes or (key.get("expires_at") is not None and type(key["expires_at"]) not in (int, float)):
                raise LBXError("Invalid or duplicate access key")
            hashes.add(key["token_hash"])
        if len(labels) != len(snapshot["access"]):
            raise LBXError("Duplicate access labels")
        aliases = set()
        for node in nodes:
            path = clean_path(node["path"], empty=True)
            if node["kind"] not in ("album", "folder") or node["sort_order"] not in SORTS:
                raise LBXError("Invalid node type or sort order")
            validate_grid(node.get("grid", {}))
            if path:
                parent_path = path.rpartition("/")[0]
                if node["parent"] != parent_path or paths[parent_path]["kind"] != "folder":
                    raise LBXError("Invalid parent folder")
            elif node["parent"] is not None:
                raise LBXError("Root may not have a parent")
            if type(node["enabled"]) is not bool or not isinstance(node["acl"], list):
                raise LBXError("Invalid enabled flag or ACL")
            for group in node["acl"]:
                if not isinstance(group, list) or not group or set(group) - labels:
                    raise LBXError("Unknown or empty access group")
            for alias in node["aliases"]:
                clean_path(alias)
                if alias in aliases or node["kind"] != "album":
                    raise LBXError("Duplicate alias or folder alias")
                aliases.add(alias)
            all_text(node["title"])
            all_text(node["description"])
        seen = set()
        for item in snapshot["media"]:
            if paths[item["album"]]["kind"] != "album" or "/" in clean_path(item["filename"]):
                raise LBXError("Invalid media path")
            if not re.fullmatch(r"[0-9a-f]{64}", item["source_hash"]):
                raise LBXError("Invalid source hash")
            if type(item["mtime"]) not in (float, int):
                raise LBXError("Invalid modification time")
            pair = (item["album"], item["filename"])
            if pair in seen:
                raise LBXError("Duplicate filename within an album")
            seen.add(pair)
            all_text(item["title"])
            all_text(item["caption"])
        cap = snapshot["site"]["max_size"]
        if type(cap) is not int or not 0 <= cap <= 20000:
            raise LBXError("Invalid max_size")
        validate_upload_mode(snapshot["site"])
        validate_featured_tags(snapshot["site"])
    except (KeyError, TypeError, AttributeError) as exc:
        raise LBXError("Malformed snapshot") from exc


class Repository:
    def __init__(self, data_dir, storage):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.data_dir / "lbx.sqlite3"
        self.storage = storage
        with self.connect() as db:
            journal = os.getenv("LBX_SQLITE_JOURNAL", "DELETE").upper()
            if journal not in ("DELETE", "WAL"):
                raise LBXError("LBX_SQLITE_JOURNAL must be DELETE or WAL")
            db.execute(f"PRAGMA journal_mode={journal}")
            db.executescript(SCHEMA)
            db.execute("INSERT OR IGNORE INTO state(id,session_secret) VALUES(1,?)", (secrets.token_hex(32),))
            # Existing galleries can render with the defaults before their next sync.
            if "grid" not in {row["name"] for row in db.execute("PRAGMA table_info(nodes)")}:
                db.execute("ALTER TABLE nodes ADD COLUMN grid TEXT NOT NULL DEFAULT '{}'")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def state(self):
        with self.connect() as db:
            return dict(db.execute("SELECT * FROM state WHERE id=1").fetchone())

    def _plan(self, db, snapshot):
        state = db.execute("SELECT * FROM state WHERE id=1").fetchone()
        if state["identity"] and json.loads(state["identity"]) != snapshot["identity"]:
            raise Conflict("This server belongs to another collection; use a fresh data directory")
        remote_nodes = {r[0] for r in db.execute("SELECT path FROM nodes")}
        local_nodes = {n["path"] for n in snapshot["nodes"]}
        remote = {(r[0], r[1]): r[2] for r in db.execute("SELECT album,filename,source_hash FROM media")}
        # Negotiate by the master's hash so the client can skip conversion
        # entirely on cache hits. Published media always reference stored bytes.
        mode = snapshot["site"].get("upload_mode", "original")
        masters = {m["source_hash"] for m in snapshot["media"]}
        if mode == "display":
            copies = dict(db.execute("SELECT master_hash,source_hash FROM display_sources WHERE max_size=?",
                                     (snapshot["site"]["max_size"],)))
            snapshot = dict(snapshot, media=[dict(m, source_hash=copies.get(m["source_hash"]))
                                             for m in snapshot["media"]])
        else:
            copies = {h: h for h in masters}
        local = {(m["album"], m["filename"]): m["source_hash"] for m in snapshot["media"]}
        known = dict(db.execute("SELECT hash, byte_size FROM sources"))
        absent = {h for h in set(local.values()) if h not in known or not self.storage.exists(source_key(h))}
        missing = sorted(h for h in masters if copies.get(h) in absent)
        # Pruning removes references only. A lost object with a surviving row
        # will be replaced, so don't count it in both retained and new bytes.
        retained = sum(known.values()) - sum(known.get(h, 0) for h in absent)
        previous = json.loads(state["site"])
        return {
            "upload_mode": mode,
            "mode_changed": bool(state["revision"]) and previous.get("upload_mode", "original") != mode,
            "revision": state["revision"], "unchanged": not missing and state["snapshot_hash"] == digest(snapshot),
            "missing": missing, "retained_source_bytes": retained, "add": len(local.keys() - remote.keys()),
            "update": sum(remote[k] != local[k] for k in local.keys() & remote.keys()),
            "remove": len(remote.keys() - local.keys()), "remove_nodes": len(remote_nodes - local_nodes),
            "albums": sum(n["kind"] == "album" for n in snapshot["nodes"]), "photos": len(local),
        }, snapshot

    def plan(self, snapshot):
        validate_snapshot(snapshot)
        with self.connect() as db:
            plan, _ = self._plan(db, snapshot)
            return plan

    def upload(self, source_hash, stream, byte_size, *, master_hash=None, display_size=None):
        if not re.fullmatch(r"[0-9a-f]{64}", source_hash):
            raise LBXError("Invalid source hash")
        if master_hash is not None or display_size is not None:
            if (not re.fullmatch(r"[0-9a-f]{64}", master_hash or "")
                    or type(display_size) is not int or not 1 <= display_size <= 20000):
                raise LBXError("Invalid display upload hash or max_size")
        stream.seek(0)
        if hashlib.file_digest(stream, "sha256").hexdigest() != source_hash:
            raise LBXError("Upload hash does not match its contents")
        stream.seek(0)
        metadata = inspect_image(stream, display_size=display_size)
        stream.seek(0)
        self.storage.put(source_key(source_hash), stream)
        with self.connect() as db:
            state = db.execute("SELECT identity FROM state WHERE id=1").fetchone()
            identity = json.loads(state[0]) if state[0] else None
            token = public_id(identity["secret"], source_hash) if identity else None
            db.execute("INSERT INTO sources(hash,public_id,byte_size,metadata) VALUES(?,?,?,?) "
                       "ON CONFLICT(hash) DO UPDATE SET byte_size=excluded.byte_size, metadata=excluded.metadata",
                       (source_hash, token, byte_size, canonical(metadata)))
            if master_hash is not None:
                db.execute("INSERT INTO display_sources(master_hash,max_size,source_hash) VALUES(?,?,?) "
                           "ON CONFLICT(master_hash,max_size) DO UPDATE SET source_hash=excluded.source_hash",
                           (master_hash, display_size, source_hash))

    def commit(self, snapshot, revision, *, prune=False):
        validate_snapshot(snapshot)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            plan, snapshot = self._plan(db, snapshot)
            if plan["revision"] != revision:
                raise Conflict("The server changed during sync; run sync again")
            if plan["missing"]:
                raise Conflict("Source uploads are incomplete; run sync again")
            if (plan["remove"] or plan["remove_nodes"]) and not prune:
                raise Conflict("Sync would remove content; run with --prune after reviewing --dry-run")
            if plan["unchanged"]:
                return dict(plan, revision=revision)
            for row in db.execute("SELECT hash FROM sources WHERE public_id IS NULL").fetchall():
                db.execute("UPDATE sources SET public_id=? WHERE hash=?",
                           (public_id(snapshot["identity"]["secret"], row[0]), row[0]))
            db.execute("CREATE TEMP TABLE incoming_nodes(path TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO incoming_nodes VALUES(?)", [(n["path"],) for n in snapshot["nodes"]])
            db.execute("CREATE TEMP TABLE incoming_media(album TEXT,filename TEXT,PRIMARY KEY(album,filename))")
            db.executemany("INSERT INTO incoming_media VALUES(?,?)", [(m["album"], m["filename"]) for m in snapshot["media"]])
            db.execute("DELETE FROM media WHERE NOT EXISTS(SELECT 1 FROM incoming_media i WHERE i.album=media.album AND i.filename=media.filename)")
            db.execute("DELETE FROM nodes WHERE path NOT IN (SELECT path FROM incoming_nodes)")
            db.execute("DELETE FROM aliases")
            db.execute("DELETE FROM access_keys")
            db.executemany("INSERT INTO access_keys VALUES(?,?,?)", [(k["label"], k["token_hash"], k.get("expires_at")) for k in snapshot["access"]])
            node_map = {n["path"]: n for n in snapshot["nodes"]}
            for node in snapshot["nodes"]:
                db.execute("""INSERT INTO nodes(path,parent,kind,title,description,tags,acl,enabled,sort_order,
                                                cover,manifest_hash,grid) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(path) DO UPDATE SET parent=excluded.parent,kind=excluded.kind,title=excluded.title,
                    description=excluded.description,tags=excluded.tags,acl=excluded.acl,enabled=excluded.enabled,
                    sort_order=excluded.sort_order,cover=excluded.cover,manifest_hash=excluded.manifest_hash,
                    grid=excluded.grid""",
                           (node["path"], node["parent"], node["kind"], canonical(node["title"]), canonical(node["description"]),
                            canonical(node["tags"]), canonical(node["acl"]), node["enabled"], node["sort_order"],
                            node["title_photo"], node["manifest_hash"], canonical(node.get("grid", {}))))
                db.executemany("INSERT INTO aliases VALUES(?,?)", [(a, node["path"]) for a in node["aliases"]])
            metadata = {r[0]: json.loads(r[1]) for r in db.execute("SELECT hash,metadata FROM sources")}
            for item in snapshot["media"]:
                search = " ".join((all_text(item["title"]), all_text(item["caption"]), " ".join(item["tags"]),
                                   all_text(node_map[item["album"]]["title"]), item["filename"],
                                   metadata[item["source_hash"]].get("camera", ""), metadata[item["source_hash"]].get("lens", "")))
                db.execute("""INSERT INTO media(album,filename,source_hash,mtime,title,caption,tags,search_text)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(album,filename) DO UPDATE SET
                    source_hash=excluded.source_hash,mtime=excluded.mtime,title=excluded.title,
                    caption=excluded.caption,tags=excluded.tags,search_text=excluded.search_text""",
                           (item["album"], item["filename"], item["source_hash"], item["mtime"],
                            canonical(item["title"]), canonical(item["caption"]), canonical(item["tags"]), search))
            db.execute("UPDATE state SET revision=revision+1,snapshot_hash=?,identity=?,site=?,synced_at=? WHERE id=1",
                       (digest(snapshot), canonical(snapshot["identity"]), canonical(snapshot["site"]), time.time()))
            return dict(plan, revision=revision + 1, unchanged=False)

    def active_keys(self, hashes):
        if not hashes:
            return {}
        with self.connect() as db:
            return dict(db.execute(
                """SELECT token_hash, label FROM access_keys
                   WHERE token_hash IN (SELECT value FROM json_each(?))
                   AND (expires_at IS NULL OR expires_at > ?)""",
                (canonical(hashes), time.time()),
            ))

    def backup(self, target):
        target = Path(target)
        if target.resolve() == self.path.resolve():
            raise LBXError("Backup destination must differ from the live database")
        target.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as source, sqlite3.connect(target) as destination:
            source.backup(destination)
