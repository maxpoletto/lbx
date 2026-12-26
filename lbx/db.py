import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from .credentials import permits
from .images import MAX_SIZE_LIMIT, inspect_image, prepare_local_variants, source_key
from .library import validate_image_settings
from .snapshot import validate_snapshot
from .util import LBXError, all_text, canonical, digest, is_digest
from .video_settings import asset_keys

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
 enabled INTEGER NOT NULL, sort_order TEXT NOT NULL, cover TEXT, title_photo TEXT, manifest_hash TEXT NOT NULL,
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
CREATE TABLE IF NOT EXISTS video_assets (
 recipe TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('poster','playback')),
 source_hash TEXT NOT NULL REFERENCES sources(hash) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS video_asset_source ON video_assets(source_hash);
CREATE TABLE IF NOT EXISTS videos (
 media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
 playback_hash TEXT NOT NULL REFERENCES sources(hash),
 original_hash TEXT REFERENCES sources(hash),
 seconds REAL NOT NULL, taken TEXT
);
CREATE TABLE IF NOT EXISTS trash (
 id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, removed_at REAL NOT NULL,
 reason TEXT NOT NULL, album TEXT NOT NULL, filename TEXT NOT NULL,
 upload_mode TEXT NOT NULL, source_hash TEXT NOT NULL REFERENCES sources(hash),
 playback_hash TEXT REFERENCES sources(hash), original_hash TEXT REFERENCES sources(hash),
 seconds REAL, taken TEXT, mtime REAL NOT NULL, title TEXT NOT NULL, caption TEXT NOT NULL, tags TEXT NOT NULL
);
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


def media_hashes(item):
    video = item.get("video", {})
    return item["source_hash"], video.get("playback"), video.get("original")


def trash_plan(remote_nodes, removed_nodes, remote, removed, needed, known):
    """Group whole albums and count each upload losing its last live reference once."""
    albums = {path: 0 for path in removed_nodes if remote_nodes[path] is not None}
    files = []
    for album, filename in removed:
        if album in albums:
            albums[album] += 1
        else:
            files.append(f"{album}/{filename}")
    retiring = {sha for hashes in remote.values() for sha in hashes if sha and sha not in needed}
    return {
        "collections": sorted(removed_nodes - albums.keys()),
        "albums": albums,
        "files": sorted(files),
        "bytes": sum(known[sha] for sha in retiring),
    }


def stage_media(db, media, revision, *, archive):
    db.execute("""CREATE TEMP TABLE incoming_media(
        album TEXT,filename TEXT,source_hash TEXT,playback_hash TEXT,original_hash TEXT,
        PRIMARY KEY(album,filename))""")
    db.executemany(
        "INSERT INTO incoming_media VALUES(?,?,?,?,?)",
        ((item["album"], item["filename"], *media_hashes(item)) for item in media),
    )
    if archive:
        # Capture old catalog values before replacing any nodes, video rows or site settings.
        db.execute(
            """INSERT INTO trash(revision,removed_at,reason,album,filename,upload_mode,
                     source_hash,playback_hash,original_hash,seconds,taken,mtime,title,caption,tags)
               SELECT ?,?,CASE WHEN i.filename IS NULL THEN 'removed' ELSE 'replaced' END,
                      m.album,m.filename,
                      CASE WHEN v.media_id IS NULL THEN coalesce(json_extract(s.site,'$.upload_mode'),'original')
                           WHEN v.original_hash IS NULL THEN 'display' ELSE 'original' END,
                      m.source_hash,v.playback_hash,v.original_hash,v.seconds,v.taken,m.mtime,m.title,m.caption,m.tags
               FROM media m JOIN state s ON s.id=1
               LEFT JOIN videos v ON v.media_id=m.id
               LEFT JOIN incoming_media i ON i.album=m.album AND i.filename=m.filename
               WHERE i.source_hash IS NOT m.source_hash OR i.playback_hash IS NOT v.playback_hash
                  OR i.original_hash IS NOT v.original_hash""",
            (revision, time.time()),
        )


def public_id(secret, source_hash):
    value = hmac.new(bytes.fromhex(secret), bytes.fromhex(source_hash), hashlib.sha256).digest()[:18]
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def allowed_sql(alias="n"):
    return f"""{alias}.enabled = 1 AND NOT EXISTS (
        SELECT 1 FROM json_each({alias}.acl) AS requirement
        WHERE NOT EXISTS (SELECT 1 FROM json_each(requirement.value) AS label
                          WHERE label.value IN (SELECT value FROM json_each(?))))"""


def can_view(node, labels):
    return permits(node["enabled"], json.loads(node["acl"]), set(labels))


@contextmanager
def published_catalog(data_dir, *, writable=False):
    """Inspect one published revision without creating or migrating a server."""
    path = Path(data_dir).resolve() / "lbx.sqlite3"
    mode = "rw" if writable else "ro"
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=30)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if writable else "BEGIN")
            state = db.execute("SELECT revision,site,synced_at,identity FROM state WHERE id=1").fetchone()
            if not state or not state["revision"] or not db.execute("SELECT 1 FROM nodes WHERE path=''").fetchone():
                raise LBXError(f"No library published in {path}. Run sync first.")
            yield db, state
    except sqlite3.Error as exc:
        raise LBXError(f"Cannot use server database {path}: {exc}") from exc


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
            columns = {row["name"] for row in db.execute("PRAGMA table_info(nodes)")}
            if "grid" not in columns:
                db.execute("ALTER TABLE nodes ADD COLUMN grid TEXT NOT NULL DEFAULT '{}'")
            if "title_photo" not in columns:
                db.execute("ALTER TABLE nodes ADD COLUMN title_photo TEXT")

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

    def _plan(self, db, snapshot, video_settings):
        state = db.execute("SELECT * FROM state WHERE id=1").fetchone()
        if state["identity"] and json.loads(state["identity"]) != snapshot["identity"]:
            raise Conflict("This server belongs to another collection; use a fresh data directory")
        # Keep every path for pruning. Only existing albums can change enablement.
        remote_nodes = dict(db.execute("SELECT path, CASE WHEN kind='album' THEN enabled END FROM nodes"))
        local_nodes = {n["path"] for n in snapshot["nodes"]}
        switched = {True: [], False: []}
        for node in snapshot["nodes"]:
            previous_enabled = remote_nodes.get(node["path"])
            if node["kind"] == "album" and previous_enabled is not None and previous_enabled != node["enabled"]:
                switched[node["enabled"]].append(node["path"])
        remote = {
            (r[0], r[1]): tuple(r[2:])
            for r in db.execute(
                """SELECT m.album,m.filename,m.source_hash,v.playback_hash,v.original_hash
               FROM media m LEFT JOIN videos v ON v.media_id=m.id"""
            )
        }
        mode = snapshot["site"].get("upload_mode", "original")
        # Negotiate with master hashes. Only stored object hashes go into the
        # published snapshot, so an unchanged sync needs no conversions.
        masters = {m["source_hash"] for m in snapshot["media"] if "video" not in m}
        copies = {h: h for h in masters}
        if mode == "display":
            copies = dict(
                db.execute(
                    "SELECT master_hash,source_hash FROM display_sources WHERE max_size=?",
                    (snapshot["site"]["max_size"],),
                )
            )
        assets = {}
        if video_settings:
            assets = {
                (kind, key): sha for kind, key, sha in db.execute("SELECT kind,recipe,source_hash FROM video_assets")
            }
        requested, projected, local = {}, [], {}
        videos = 0
        for item in snapshot["media"]:
            master = item["source_hash"]
            if video := item.get("video"):
                videos += 1
                keys = asset_keys(master, video_settings[item["album"]], video["poster_time"])
                resolved = {}
                for kind, key in keys.items():
                    resolved[kind] = requested[key] = master if kind == "original" else assets.get((kind, key))
                poster = resolved.pop("poster")
                stored = dict(item, source_hash=poster, video=dict(video, **resolved))
            else:
                stored = dict(item, source_hash=copies.get(master))
            projected.append(stored)
            local[item["album"], item["filename"]] = media_hashes(stored)
        snapshot = dict(snapshot, media=projected)
        known = dict(db.execute("SELECT hash, byte_size FROM sources"))
        movies = {r[0] for r in db.execute("SELECT hash FROM sources WHERE json_extract(metadata,'$.video')=1")}
        images = {value[0] for value in local.values()}
        if images & movies:
            raise LBXError("Cannot use a video file as an image source")
        needed = images | set(requested.values())
        absent = (needed - known.keys()) | self.storage.missing_sources(needed & known.keys())
        missing = sorted(h for h in masters if copies.get(h) in absent)
        video_uploads = sorted(key for key, sha in requested.items() if sha in absent)
        # Pruning removes references only. A lost object with a surviving row
        # will be replaced, so don't count it in both retained and new bytes.
        retained = sum(known.values()) - sum(known.get(h, 0) for h in absent)
        previous = json.loads(state["site"])
        removed = remote.keys() - local.keys()
        removed_nodes = remote_nodes.keys() - local_nodes
        updates = sum(remote[k] != local[k] for k in local.keys() & remote.keys())
        return {
            "upload_mode": mode,
            "mode_changed": bool(state["revision"]) and previous.get("upload_mode", "original") != mode,
            "revision": state["revision"],
            "unchanged": not missing and not video_uploads and state["snapshot_hash"] == digest(snapshot),
            "missing": missing,
            "retained_source_bytes": retained,
            "add": len(local.keys() - remote.keys()),
            "update": updates,
            "remove": len(removed),
            "removed_videos": sum(remote[k][1] is not None for k in removed),
            "remove_nodes": len(removed_nodes),
            "trash": trash_plan(remote_nodes, removed_nodes, remote, removed, needed, known)
            if removed or removed_nodes or updates
            else {},
            "disabled_albums": sorted(switched[False]),
            "enabled_albums": sorted(switched[True]),
            "albums": sum(n["kind"] == "album" for n in snapshot["nodes"]),
            "photos": len(local) - videos,
            **(
                {"videos": videos, "video_uploads": video_uploads, "video_overrides": True}
                if "video" in snapshot["site"]
                else {}
            ),
        }, snapshot

    def plan(self, snapshot):
        video_settings = validate_snapshot(snapshot)
        with self.connect() as db:
            plan, _ = self._plan(db, snapshot, video_settings)
            if self.storage.prewarm:
                plan["prewarm"] = True
            return plan

    def record_source(self, db, source_hash, byte_size, metadata, *, poster=None, playback=None):
        state = db.execute("SELECT identity FROM state WHERE id=1").fetchone()
        identity = json.loads(state[0]) if state[0] else None
        token = public_id(identity["secret"], source_hash) if identity else None
        previous = db.execute("SELECT metadata FROM sources WHERE hash=?", (source_hash,)).fetchone()
        if previous and json.loads(previous[0]).get("video") != metadata.get("video"):
            raise LBXError("Conflicting source types for this hash")
        db.execute(
            "INSERT INTO sources(hash,public_id,byte_size,metadata) VALUES(?,?,?,?) "
            "ON CONFLICT(hash) DO UPDATE SET byte_size=excluded.byte_size, metadata=excluded.metadata",
            (source_hash, token, byte_size, canonical(metadata)),
        )
        if poster or playback:
            db.execute(
                "INSERT INTO video_assets(recipe,kind,source_hash) VALUES(?,?,?) "
                "ON CONFLICT(recipe) DO UPDATE SET source_hash=excluded.source_hash, kind=excluded.kind",
                (poster or playback, "poster" if poster else "playback", source_hash),
            )

    def upload(
        self, source_hash, stream, byte_size, *, master_hash=None, display_size=None, preview_site=None, poster=None
    ):
        if not is_digest(source_hash):
            raise LBXError("Invalid source hash")
        display_upload = master_hash is not None or display_size is not None
        if poster is not None and (display_upload or not is_digest(poster)):
            raise LBXError("Invalid video poster key")
        if display_upload and (
            not is_digest(master_hash) or type(display_size) is not int or not 1 <= display_size <= MAX_SIZE_LIMIT
        ):
            raise LBXError("Invalid display upload hash or max_size")
        stream.seek(0)
        if hashlib.file_digest(stream, "sha256").hexdigest() != source_hash:
            raise LBXError("Upload hash does not match its contents")
        stream.seek(0)
        if preview_site is not None:
            validate_image_settings(preview_site)

        def prepare(image):
            if self.storage.prewarm and preview_site is not None:
                prepare_local_variants(self.storage, source_hash, stream, image, preview_site, display=display_upload)

        metadata = inspect_image(stream, display_size=display_size, on_decoded=prepare)
        stream.seek(0)
        with self.connect() as db:
            self.record_source(db, source_hash, byte_size, metadata, poster=poster)
            if master_hash is not None:
                db.execute(
                    "INSERT INTO display_sources(master_hash,max_size,source_hash) VALUES(?,?,?) "
                    "ON CONFLICT(master_hash,max_size) DO UPDATE SET source_hash=excluded.source_hash",
                    (master_hash, display_size, source_hash),
                )
            # Serialize the object replacement with maintenance. A failed
            # storage write rolls back both rows before they become visible.
            self.storage.put(source_key(source_hash), stream)

    def commit(self, snapshot, revision, *, prune=False):
        video_settings = validate_snapshot(snapshot)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            plan, snapshot = self._plan(db, snapshot, video_settings)
            if plan["revision"] != revision:
                raise Conflict("The server changed during sync; run sync again")
            if plan["missing"] or plan.get("video_uploads"):
                raise Conflict("Source uploads are incomplete; run sync again")
            if (plan["remove"] or plan["remove_nodes"]) and not prune:
                raise Conflict("Sync would remove content. Preview with --prune and confirm with --prune --apply")
            if plan["unchanged"]:
                return dict(plan, revision=revision)
            for row in db.execute("SELECT hash FROM sources WHERE public_id IS NULL").fetchall():
                db.execute(
                    "UPDATE sources SET public_id=? WHERE hash=?",
                    (public_id(snapshot["identity"]["secret"], row[0]), row[0]),
                )
            db.execute("CREATE TEMP TABLE incoming_nodes(path TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO incoming_nodes VALUES(?)", [(n["path"],) for n in snapshot["nodes"]])
            stage_media(db, snapshot["media"], revision + 1, archive=plan["remove"] or plan["update"])
            db.execute(
                "DELETE FROM media WHERE NOT EXISTS(SELECT 1 FROM incoming_media i WHERE i.album=media.album AND i.filename=media.filename)"
            )
            db.execute("DELETE FROM nodes WHERE path NOT IN (SELECT path FROM incoming_nodes)")
            db.execute("DELETE FROM aliases")
            db.execute("DELETE FROM access_keys")
            db.executemany(
                "INSERT INTO access_keys VALUES(?,?,?)",
                [(k["label"], k["token_hash"], k.get("expires_at")) for k in snapshot["access"]],
            )
            node_map = {n["path"]: n for n in snapshot["nodes"]}
            for node in snapshot["nodes"]:
                db.execute(
                    """INSERT INTO nodes(path,parent,kind,title,description,tags,acl,enabled,sort_order,
                                                cover,title_photo,manifest_hash,grid) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(path) DO UPDATE SET parent=excluded.parent,kind=excluded.kind,title=excluded.title,
                    description=excluded.description,tags=excluded.tags,acl=excluded.acl,enabled=excluded.enabled,
                    sort_order=excluded.sort_order,cover=excluded.cover,title_photo=excluded.title_photo,
                    manifest_hash=excluded.manifest_hash,
                    grid=excluded.grid""",
                    (
                        node["path"],
                        node["parent"],
                        node["kind"],
                        canonical(node["title"]),
                        canonical(node["description"]),
                        canonical(node["tags"]),
                        canonical(node["acl"]),
                        node["enabled"],
                        node["sort_order"],
                        # Older clients sent one card image under title_photo.
                        node.get("highlight_photo", node.get("title_photo")),
                        node.get("title_photo") if "highlight_photo" in node else None,
                        node["manifest_hash"],
                        canonical(node.get("grid", {})),
                    ),
                )
                db.executemany("INSERT INTO aliases VALUES(?,?)", [(a, node["path"]) for a in node["aliases"]])
            metadata = {r[0]: json.loads(r[1]) for r in db.execute("SELECT hash,metadata FROM sources")}
            db.execute("DELETE FROM videos")
            for item in snapshot["media"]:
                search = " ".join(
                    (
                        all_text(item["title"]),
                        all_text(item["caption"]),
                        " ".join(item["tags"]),
                        all_text(node_map[item["album"]]["title"]),
                        item["filename"],
                        metadata[item["source_hash"]].get("camera", ""),
                        metadata[item["source_hash"]].get("lens", ""),
                    )
                )
                db.execute(
                    """INSERT INTO media(album,filename,source_hash,mtime,title,caption,tags,search_text)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(album,filename) DO UPDATE SET
                    source_hash=excluded.source_hash,mtime=excluded.mtime,title=excluded.title,
                    caption=excluded.caption,tags=excluded.tags,search_text=excluded.search_text""",
                    (
                        item["album"],
                        item["filename"],
                        item["source_hash"],
                        item["mtime"],
                        canonical(item["title"]),
                        canonical(item["caption"]),
                        canonical(item["tags"]),
                        search,
                    ),
                )
                if video := item.get("video"):
                    db.execute(
                        """INSERT INTO videos(media_id,playback_hash,original_hash,seconds,taken)
                           SELECT id,?,?,?,? FROM media WHERE album=? AND filename=?""",
                        (
                            video["playback"],
                            video.get("original"),
                            video["seconds"],
                            video.get("taken"),
                            item["album"],
                            item["filename"],
                        ),
                    )
            db.execute(
                "UPDATE state SET revision=revision+1,snapshot_hash=?,identity=?,site=?,synced_at=? WHERE id=1",
                (digest(snapshot), canonical(snapshot["identity"]), canonical(snapshot["site"]), time.time()),
            )
            return dict(plan, revision=revision + 1, unchanged=False)

    def active_keys(self, hashes):
        if not hashes:
            return {}
        with self.connect() as db:
            return dict(
                db.execute(
                    """SELECT token_hash, label FROM access_keys
                   WHERE token_hash IN (SELECT value FROM json_each(?))
                   AND (expires_at IS NULL OR expires_at > ?)""",
                    (canonical(hashes), time.time()),
                )
            )

    def backup(self, target):
        target = Path(target)
        if target.resolve() == self.path.resolve():
            raise LBXError("Backup destination must differ from the live database")
        target.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as source, sqlite3.connect(target) as destination:
            source.backup(destination)
