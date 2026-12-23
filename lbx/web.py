"""Viewer and owner API. All media delivery passes through the same ACL."""

import io
import json
import os
import re
import secrets
import tempfile
from datetime import timedelta
from functools import lru_cache, wraps
from pathlib import Path
from urllib.parse import urlencode

from flask import Flask, abort, g, jsonify, redirect, render_template, request, send_file, session, url_for
from flask.sessions import SecureCookieSessionInterface
from markdown_it import MarkdownIt
from markupsafe import Markup
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from .credentials import MAX_VIEWER_KEYS, token_hash
from .db import Conflict, Repository, allowed_sql, can_view
from .images import (
    CACHE_FORMATS,
    MAX_UPLOAD_BYTES,
    SIZES,
    UPLOAD_SPOOL_BYTES,
    cache_formats,
    stored_display_edge,
    variant,
)
from .library import GRID_DEFAULTS, LANGUAGE, SORTS
from .playback import playback_response
from .progress import duration
from .storage import storage_from_environment
from .tree import published_report
from .urls import content_url
from .util import LBXError, canonical, text_value
from .video_upload import CHUNK_BYTES, accept_chunk, uploaded_bytes

PAGE_SIZE = 48
MEDIA_COLUMNS = "m.album, m.filename, m.title, m.caption, m.tags, s.public_id, s.metadata, v.seconds, v.taken"
MEDIA_FROM = " FROM media m JOIN sources s ON s.hash=m.source_hash LEFT JOIN videos v ON v.media_id=m.id"
CARD_PAGE_SIZE = 24
HOME_PREVIEW = 12  # Two rows at the widest layout.
SECTIONS = {"collections": "Collections", "tags": "Tags", "albums": "Recent albums"}


class ViewerSession(SecureCookieSessionInterface):
    def get_cookie_secure(self, app):
        return request.is_secure or super().get_cookie_secure(app)


def viewer_url(path=None):
    if path is None:
        path = request.path.lstrip("/")
    query = urlencode([(name, value) for name, value in request.args.items(multi=True) if name != "key"])
    return content_url(path) + ("?" + query if query else "")


def viewer_format(site):
    formats = cache_formats(site)
    explicit = request.args.get("fmt")
    if explicit:
        if explicit not in CACHE_FORMATS:
            abort(400, "Unknown image format")
        if explicit not in formats:
            abort(406, "Image format disabled for this library")
        return explicit
    if not request.headers.get("Accept"):
        return formats[0]
    match = request.accept_mimetypes.best_match([f"image/{fmt}" for fmt in formats])
    if not match:
        abort(406, "No acceptable image format")
    return match.removeprefix("image/")


def unlock_target():
    target = request.form.get("next", "/")
    if not target.startswith("/") or target.startswith("//") or "\\" in target or not target.isprintable():
        return "/"
    return target


def lookup_node(db, path):
    """Prefer a real path, even when a folder shadows an album alias."""
    node = db.execute("SELECT * FROM nodes WHERE path=?", (path,)).fetchone()
    if node:
        return node
    return db.execute("SELECT n.* FROM aliases a JOIN nodes n ON n.path=a.path WHERE a.alias=?", (path,)).fetchone()


def create_app(data_dir=None, api_key=None, storage=None):
    data_dir = Path(data_dir or os.getenv("LBX_DATA_DIR", "./data"))
    api_key = api_key if api_key is not None else os.getenv("LBX_API_KEY", "")
    repository = Repository(data_dir, storage or storage_from_environment(data_dir))
    app = Flask(__name__, static_url_path="/_/static")
    app.config.update(
        SECRET_KEY=repository.state()["session_secret"],
        MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
        SESSION_COOKIE_NAME="lbx_viewer",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    )
    app.extensions["lbx"] = repository
    app.session_interface = ViewerSession()
    hops = int(os.getenv("LBX_PROXY_HOPS", "0"))
    if hops:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)
    markdown = MarkdownIt("commonmark", {"html": False})
    app.jinja_env.filters["markdown"] = lambda value: Markup(markdown.render(value))
    app.jinja_env.globals.update(sort_options=SORTS, sizes=SIZES)

    def owner(function):
        @wraps(function)
        def authenticated(*args, **kwargs):
            supplied = request.headers.get("Authorization", "")
            if not api_key or not secrets.compare_digest(supplied.encode(), ("Bearer " + api_key).encode()):
                return jsonify(error="Owner authentication required"), 401
            return function(*args, **kwargs)

        return authenticated

    def remember_keys(tokens):
        previous = session.get("keys", [])
        presented = dict.fromkeys(token_hash(token) for token in tokens if len(token) <= 512)
        active = repository.active_keys([*previous, *presented])
        accepted = [key for key in presented if key in active]
        if not accepted:
            abort(403, "This sharing key is invalid or has expired.")
        # Keep newly presented keys even when the cookie is at capacity.
        retained = [key for key in previous if key in active and key not in presented]
        session["keys"] = (retained + accepted)[-MAX_VIEWER_KEYS:]
        session.permanent = True

    @app.before_request
    def viewer():
        lang = request.args.get("lang", "en")
        g.lang = lang if LANGUAGE.fullmatch(lang) else "en"
        if "key" in request.args and not request.path.startswith("/_/api/"):
            remember_keys(request.args.getlist("key"))
            return redirect(viewer_url(), code=303)
        if request.method in ("GET", "HEAD") and request.endpoint != "static":
            g.labels = list(repository.active_keys(session.get("keys", [])).values())

    @app.after_request
    def headers(response):
        response.headers.update(
            {
                "X-Robots-Tag": "noindex, nofollow",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
            }
        )
        if not request.path.startswith("/_/static/"):
            response.headers["Cache-Control"] = "private, no-store"
            response.vary.add("Cookie")
        return response

    @app.get("/robots.txt")
    def robots():
        return "User-agent: *\nDisallow: /\n", 200, {"Content-Type": "text/plain"}

    @app.get("/_/health")
    def health():
        return jsonify(status="ok")

    @app.get("/_/api/v1/catalog")
    @owner
    def catalog():
        return jsonify(published_report(repository.data_dir))

    @app.get("/_/api/v1/status")
    @owner
    def status():
        state = repository.state()
        site = json.loads(state["site"])
        with repository.connect() as db:
            albums = db.execute("SELECT count(*) FROM nodes WHERE kind='album'").fetchone()[0]
            photos = db.execute("SELECT count(*) FROM media").fetchone()[0]
            videos = db.execute("SELECT count(*) FROM videos").fetchone()[0]
            sources = db.execute("SELECT count(*),coalesce(sum(byte_size),0) FROM sources").fetchone()
        return jsonify(
            site_id=json.loads(state["identity"])["site_id"] if state["identity"] else None,
            revision=state["revision"],
            synced_at=state["synced_at"],
            albums=albums,
            upload_mode=site.get("upload_mode", "original"),
            cache_formats=cache_formats(site),
            max_size=site.get("max_size", 0),
            photos=photos - videos,
            videos=videos,
            sources=sources[0],
            source_bytes=sources[1],
        )

    @app.post("/_/api/v1/sync/negotiate")
    @owner
    def negotiate():
        return jsonify(repository.plan(request.get_json()))

    @app.put("/_/api/v1/sources/<source_hash>")
    @owner
    def upload(source_hash):
        with tempfile.SpooledTemporaryFile(max_size=UPLOAD_SPOOL_BYTES) as stream:
            total = 0
            # Gunicorn marks the stream as terminated. Werkzeug treats a read
            # past the configured limit as a 413, even if it only checks for EOF.
            limit = request.max_content_length
            request.max_content_length = limit + 1
            while chunk := request.stream.read(1024 * 1024):
                total += len(chunk)
                if total > limit:
                    abort(413)
                stream.write(chunk)
            preview_site = None
            if "cap" in request.args:
                preview_site = {
                    "max_size": request.args.get("cap", type=int),
                    "cache_formats": request.args.getlist("fmt"),
                }
            repository.upload(
                source_hash,
                stream,
                total,
                preview_site=preview_site,
                poster=request.args.get("poster"),
                master_hash=request.args.get("master"),
                display_size=request.args.get("max_size", type=int),
            )
        return jsonify(stored=source_hash), 201

    @app.route("/_/api/v1/videos/<sha>", methods=["GET", "PUT"])
    @owner
    def upload_video(sha):
        if request.method != "PUT":
            return jsonify(offset=uploaded_bytes(repository, sha))
        request.max_content_length = CHUNK_BYTES + 1
        return jsonify(
            accept_chunk(
                repository,
                sha,
                request.get_data(cache=False),
                offset=request.args.get("offset", type=int),
                size=request.args.get("size", type=int),
                playback=request.args.get("playback"),
            )
        )

    @app.post("/_/api/v1/sync/commit")
    @owner
    def commit():
        body = request.get_json()
        if not isinstance(body, dict) or not {"snapshot", "revision"} <= body.keys():
            raise LBXError("A snapshot and revision are required")
        return jsonify(repository.commit(body["snapshot"], body["revision"], prune=body.get("prune") is True))

    @app.post("/_/unlock")
    def unlock():
        remember_keys(request.form.getlist("key"))
        return redirect(unlock_target(), code=303)

    @app.post("/_/logout")
    def logout():
        csrf = session.get("csrf")
        if not csrf or not secrets.compare_digest(request.form.get("csrf", "").encode(), csrf.encode()):
            abort(400)
        session.clear()
        return redirect("/", code=303)

    @app.get("/_/video/<path:entry>")
    def play_video(entry):
        album, _, filename = entry.rpartition("/")
        with repository.connect() as db:
            source = db.execute(
                f"""SELECT s.hash,s.public_id,s.byte_size,m.filename FROM media m
                    JOIN nodes n ON n.path=m.album JOIN videos v ON v.media_id=m.id
                    JOIN sources s ON s.hash=v.playback_hash
                    WHERE m.album=? AND m.filename=? AND {allowed_sql()}""",
                (album, filename, canonical(g.labels)),
            ).fetchone()
        if not source:
            abort(404)
        return playback_response(repository.storage, source)

    @app.get("/_/raw/<path:entry>")
    @app.get("/_/m/<token>")
    def media_bytes(token=None, entry=None):
        conditions = [allowed_sql()]
        params = [canonical(g.labels)]
        if token is not None:
            conditions.append("s.public_id=?")
            params.append(token)
            entry = request.args.get("entry")
        if entry is not None:
            album, _, filename = entry.rpartition("/")
            conditions.append("m.album=? AND m.filename=?")
            params.extend((album, filename))
        with repository.connect() as db:
            source = db.execute(
                f"""SELECT s.hash, s.metadata, state.site, m.filename FROM sources s JOIN media m ON m.source_hash=s.hash
                    JOIN nodes n ON n.path=m.album JOIN state ON state.id=1
                    WHERE {" AND ".join(conditions)} LIMIT 1""",
                params,
            ).fetchone()
        if not source:
            abort(404)
        size = request.args.get("size", "large")
        if size not in SIZES:
            abort(400, "Unknown image size")
        site = json.loads(source["site"])
        fmt = viewer_format(site)
        cap = site.get("max_size", 0)
        display_edge = stored_display_edge(site, source["metadata"])
        payload = variant(repository.storage, source["hash"], size=size, fmt=fmt, cap=cap, display_edge=display_edge)
        stem = Path(source["filename"]).stem if entry is not None else token
        response = send_file(
            io.BytesIO(payload),
            mimetype="image/webp" if fmt == "webp" else "image/jpeg",
            as_attachment=request.args.get("download") == "1",
            download_name=f"{stem}.{fmt if fmt == 'webp' else 'jpg'}",
        )
        response.vary.add("Accept")
        return response

    def grid_settings(row):
        return GRID_DEFAULTS | json.loads(row["grid"]) if row else GRID_DEFAULTS

    def node_dict(row):
        node = dict(row)
        for field in ("title", "description"):
            node[field] = text_value(json.loads(node[field]), g.lang)
        node["tags"] = json.loads(node["tags"])
        node["grid"] = grid_settings(row)
        node["private"] = bool(json.loads(node["acl"]))
        node["url"] = content_url(node["path"])
        return node

    def media_dict(row, number):
        item = dict(row)
        item["number"] = number
        for field in ("title", "caption"):
            item[field] = text_value(json.loads(item[field]), g.lang)
        # Keep filename fallbacks for the grid and search, but omit them in the viewer.
        names = ("", item["filename"], Path(item["filename"]).stem)
        item["has_title"] = item["title"] not in names
        item["has_caption"] = item["caption"] not in names
        item["tags"] = json.loads(item["tags"])
        item["metadata"] = json.loads(item["metadata"])
        entry = item.pop("album") + "/" + item["filename"]
        item["url"] = content_url(entry)
        item["image"] = "/_/m/" + item.pop("public_id")
        seconds, taken = item.pop("seconds"), item.pop("taken")
        if seconds is not None:
            item["metadata"]["taken"] = taken
            item["duration"] = duration(max(1, round(seconds)))
            item["playback"] = "/_/video" + item["url"]
            item["download"] = item["playback"] + "?download=1"
        else:
            item["download"] = item["image"] + "?" + urlencode({"size": "original", "download": 1, "entry": entry})
        return item

    def photo_page(rows, page):
        first = (page - 1) * PAGE_SIZE + 1
        return [media_dict(row, number) for number, row in enumerate(rows, start=first)]

    def gallery_batch(db, page, total, **content):
        revision = db.execute("SELECT revision FROM state WHERE id=1").fetchone()[0]
        return jsonify(page=page, total=total, revision=revision, **content)

    def photo_batch(db, photos, grid, page, total):
        html = render_template("photo_tiles.html", photos=photos, grid=grid, incremental=True)
        return gallery_batch(db, page, total, photos=photos, html=html)

    def card_batch(db, page, total, **groups):
        # A collection can cross from subfolders into albums in one batch.
        blocks = {
            kind: render_template(
                "cover_tiles.html", kind=kind, items=items, page=page, language=g.lang, incremental=True
            )
            for kind, items in groups.items()
            if items
        }
        return gallery_batch(db, page, total, blocks=blocks)

    @lru_cache(maxsize=16)
    def tag_index(revision, labels):
        # Count once per revision and set of access labels. Prefer a different
        # matching photo for each tag, even when an album shares several tags.
        counts, first, covers, used = {}, {}, {}, set()
        with repository.connect() as db:
            rows = db.execute(
                f"""SELECT m.tags,s.public_id FROM media m
                JOIN nodes n ON n.path=m.album JOIN sources s ON s.hash=m.source_hash
                WHERE m.tags<>'[]' AND {allowed_sql()} ORDER BY m.album,m.filename""",
                (labels,),
            )
            for tags, photo in rows:
                for name in json.loads(tags):
                    counts[name] = counts.get(name, 0) + 1
                    first.setdefault(name, photo)
                    if name not in covers and photo not in used:
                        covers[name] = photo
                        used.add(photo)
        return {
            name: {
                "title": name,
                "count": counts[name],
                "cover_url": "/_/m/" + covers.get(name, first[name]) + "?size=small",
            }
            for name in sorted(counts, key=str.casefold)
        }

    def visible_collections(db):
        # Walk up from accessible albums. UNION visits each parent once, even
        # when many albums share it. An empty but enabled album still counts.
        labels = canonical(g.labels)
        rows = db.execute(
            f"""
            WITH RECURSIVE visible(path, parent) AS (
                SELECT n.path, n.parent FROM nodes n WHERE n.kind='album' AND {allowed_sql()}
                UNION
                SELECT n.path, n.parent FROM nodes n JOIN visible v ON n.path=v.parent
                WHERE {allowed_sql()}
            )
            SELECT n.* FROM nodes n JOIN visible v ON n.path=v.path
            WHERE n.kind='folder' AND n.path<>'' ORDER BY n.path
        """,
            (labels, labels),
        )
        return {row["path"]: row for row in rows}

    def common(db, collections):
        state = repository.state()
        site = json.loads(state["site"]) or {"name": "LBX", "author": ""}
        labels = canonical(g.labels)
        folders = collections.values()
        tags = tag_index(state["revision"], labels)
        featured = [tags[name] for name in site.get("featured_tags", tags) if name in tags]
        counts = db.execute(
            f"SELECT count(*) FROM media m JOIN nodes n ON n.path=m.album WHERE {allowed_sql()}", (labels,)
        ).fetchone()[0]
        session.setdefault("csrf", secrets.token_hex(16))
        # The menus feature top-level folders and curated tags. Search also
        # suggests nested collections and tags that aren't featured.
        suggestions = {
            "collections": [[text_value(json.loads(n["title"]), g.lang), content_url(n["path"])] for n in folders],
            "tags": list(tags),
        }
        return {
            "site": site,
            "revision": state["revision"],
            "navigation": [node_dict(n) for n in folders if not n["parent"]],
            "featured": featured,
            "suggestions": suggestions,
            "photo_count": counts,
            "has_keys": bool(session.get("keys")),
            "csrf": session["csrf"],
            "language": g.lang,
        }

    def search_sql(tag, q):
        words = re.findall(r"\w+", q, flags=re.UNICODE)[:12]
        predicates, params = [allowed_sql()], [canonical(g.labels)]
        if words:
            predicates.append("m.id IN (SELECT rowid FROM media_fts WHERE media_fts MATCH ?)")
            params.append(" AND ".join('"' + word + '"*' for word in words))
        if tag:
            predicates.append("? IN (SELECT value FROM json_each(m.tags))")
            params.append(tag)
        if not words and not tag:
            predicates.append("0")
        query = MEDIA_FROM + " JOIN nodes n ON n.path=m.album WHERE " + " AND ".join(predicates)
        return query, params

    def album_sql(filters):
        """Use the same ordered, authorized album list for cards and arrows."""
        if tag := filters.get("tag"):
            query, params = search_sql(tag, filters.get("q", ""))
            return "SELECT n.*, count(*) AS matches" + query + " GROUP BY m.album ORDER BY m.album", params
        albums = f"SELECT n.* FROM nodes n WHERE n.kind='album' AND {allowed_sql()}"
        labels = canonical(g.labels)
        if q := filters.get("q"):
            # Plain text search has a single shelf of title matches.
            return albums + " AND instr(lower(n.title),lower(?))>0 ORDER BY n.path LIMIT ?", (labels, q, CARD_PAGE_SIZE)
        if "via" in filters:
            return (
                albums + " ORDER BY coalesce((SELECT max(m.mtime) FROM media m WHERE m.album=n.path),0) DESC,n.path",
                (labels,),
            )
        return albums + " AND n.parent=? ORDER BY n.path", (labels, filters["parent"])

    @lru_cache(maxsize=16)
    def album_order(revision, query, params):
        # Reuse only the paths and titles. The bound parameters include the
        # viewer's active access labels as well as any search and tag filters.
        with repository.connect() as db:
            return db.execute(f"SELECT path,title FROM ({query})", params).fetchall()

    def adjacent(rows, field, current):
        """Rows must be in display order and already filtered for this viewer."""
        index = next((i for i, row in enumerate(rows) if row[field] == current), None)
        if index is None:
            return {}, None
        return {
            direction: rows[position]
            for direction, position in (("prev", index - 1), ("next", index + 1))
            if 0 <= position < len(rows)
        }, index

    def neighbors(rows, path):
        peers, index = adjacent(list(rows), "path", path)
        return {
            direction: {"url": content_url(row["path"]), "title": text_value(json.loads(row["title"]), g.lang)}
            for direction, row in peers.items()
        }, index

    def page_params(index):
        return {"page": index // CARD_PAGE_SIZE + 1} if index >= CARD_PAGE_SIZE else {}

    def navigate(db, node, collections, revision):
        """Choose neighbors and the page containing this card when going up."""
        parent = node["parent"]
        folders = [row for row in collections.values() if row["parent"] == parent]
        node["filters"] = {}
        if node["kind"] == "folder":
            links, index = neighbors(folders, node["path"])
        else:
            filters = {key: request.args[key] for key in ("tag", "q") if request.args.get(key)}
            if "q" in filters:
                filters["q"] = filters["q"][:200]
            if not filters and request.args.get("via") in ("recent", "home"):
                filters["via"] = request.args["via"]
            if filters:
                query, params = album_sql(filters)
                links, index = neighbors(album_order(revision, query, tuple(params)), node["path"])
                # The album may no longer match a bookmarked search.
                if index is not None:
                    node.update(neighbors=links, filters=filters)
                    if "via" in filters:
                        params = {} if filters["via"] == "home" and index < HOME_PREVIEW else {"section": "albums"}
                        node.update(up="/", up_params=params | page_params(index), origin=SECTIONS["albums"])
                    else:
                        tag = filters.get("tag")
                        params = dict(filters, view="albums") if tag else filters
                        node.update(
                            up=url_for("search"),
                            up_params=params | page_params(index),
                            origin="#" + tag if tag else "Search",
                        )
                    return
            links, index = neighbors(db.execute(*album_sql({"parent": parent})), node["path"])
            index += len(folders)
        params = {}
        if parent:
            params = page_params(index)
        elif node["kind"] == "folder" and index >= HOME_PREVIEW:
            params = {"section": "collections", **page_params(index)}
        node.update(neighbors=links, up=content_url(parent), up_params=params)

    def cards(db, nodes, filters=None):
        result = []
        for node in nodes:
            # Album rows are already authorized. For folders, check every descendant
            # album before looking up its photos through the (album, filename) index.
            if node["kind"] == "album":
                condition, params = "m.album=?", (node["path"],)
            else:
                condition = f"m.album IN (SELECT n.path FROM nodes n WHERE substr(n.path,1,?)=? AND {allowed_sql()})"
                params = (len(node["path"]) + 1, node["path"] + "/", canonical(g.labels))
            matched = db.execute(
                f"""SELECT s.public_id FROM media m JOIN sources s ON s.hash=m.source_hash
                WHERE {condition} ORDER BY (m.filename=?) DESC,m.album,m.filename LIMIT 1""",
                (*params, node["cover"] or ""),
            ).fetchone()
            node["count"] = db.execute(f"SELECT count(*) FROM media m WHERE {condition}", params).fetchone()[0]
            node["cover_url"] = "/_/m/" + matched["public_id"] + "?size=small" if matched else None
            node["filters"] = filters or {}
            result.append(node)
        return result

    def home(db, context, root, page):
        tiles = request.args.get("tiles") == "1"
        section = request.args.get("section", "albums" if page > 1 or tiles else "")
        if section and section not in SECTIONS:
            abort(404)
        limit = CARD_PAGE_SIZE if section else HOME_PREVIEW
        start = (page - 1) * limit
        labels = canonical(g.labels)
        totals = {"collections": len(context["navigation"]), "tags": len(context["featured"])}
        blocks = {}
        if not section or section == "collections":
            blocks["collections"] = cards(db, context["navigation"][start : start + limit])
        if not section or section == "tags":
            blocks["tags"] = context["featured"][start : start + limit]
        if not section or section == "albums":
            albums = f"FROM nodes n WHERE n.kind='album' AND {allowed_sql()}"
            totals["albums"] = db.execute("SELECT count(*) " + albums, (labels,)).fetchone()[0]
            filters = {"via": "recent" if section else "home"}
            query, params = album_sql(filters)
            recent = db.execute(query + " LIMIT ? OFFSET ?", (*params, limit, start))
            blocks["albums"] = cards(db, map(node_dict, recent), filters)
        count = totals.get(section, 0)
        if tiles and section:
            return card_batch(db, page, count, **blocks)
        pages = max(1, (count + limit - 1) // limit)
        return render_template(
            "gallery.html",
            **context,
            view="home",
            node=root,
            section=section,
            blocks=blocks,
            totals=totals,
            card_count=count,
            headings=SECTIONS,
            page=page,
            pages=pages,
        )

    @app.get("/_/search")
    def search():
        q = request.args.get("q", "").strip()[:200]
        tag = request.args.get("tag", "")
        if not tag and q.startswith("#") and q[1:].strip():
            tag, q = q[1:].strip(), ""
        tag_view = ""
        if tag:
            mode = request.args.get("view", request.cookies.get("lbx_tag_view"))
            tag_view = "photos" if mode == "photos" else "albums"
        page = max(1, min(1_000_000, request.args.get("page", 1, type=int)))
        with repository.connect() as db:
            query, params = search_sql(tag, q)
            tiles = request.args.get("tiles") == "1"
            # Both tabs count the same authorized photos, including inherited
            # tags. Only photo batches can skip the album count.
            count_albums = tag and (not tiles or tag_view == "albums")
            total, album_count = db.execute(
                "SELECT count(*), " + ("count(DISTINCT m.album)" if count_albums else "0") + query, params
            ).fetchone()
            photos, album_rows, grid = [], [], None
            filters = {k: v for k, v in (("tag", tag), ("q", q)) if v}
            if tag_view == "albums":
                query, params = album_sql(filters)
                album_rows = db.execute(
                    query + " LIMIT ? OFFSET ?",
                    (*params, CARD_PAGE_SIZE, (page - 1) * CARD_PAGE_SIZE),
                ).fetchall()
                pages = (album_count + CARD_PAGE_SIZE - 1) // CARD_PAGE_SIZE
            else:
                rows = db.execute(
                    f"SELECT {MEDIA_COLUMNS}" + query + " ORDER BY m.album,m.filename LIMIT ? OFFSET ?",
                    (*params, PAGE_SIZE, (page - 1) * PAGE_SIZE),
                ).fetchall()
                photos = photo_page(rows, page)
                grid = grid_settings(db.execute("SELECT grid FROM nodes WHERE path=''").fetchone())
                if tiles:
                    return photo_batch(db, photos, grid, page, total)
                pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
                if q and not tag:
                    album_rows = db.execute(*album_sql(filters))
            albums = cards(db, map(node_dict, album_rows), filters)
            if tiles:
                return card_batch(db, page, album_count, albums=albums)
            context = common(db, visible_collections(db))
            results = {"up": "/", "up_params": {}, "neighbors": {}}
            if tag and not q:
                peers, index = adjacent(context["featured"], "title", tag)
                results["neighbors"] = peers
                if index is not None and index >= HOME_PREVIEW:
                    results["up_params"] = {"section": "tags", **page_params(index)}
            return render_template(
                "gallery.html",
                **context,
                view="search",
                node=results,
                grid=grid,
                breadcrumbs=[],
                albums=albums,
                card_count=album_count if tag_view == "albums" else 0,
                folders=[],
                photos=photos,
                total=total,
                page=page,
                pages=max(1, pages),
                query=q,
                tag=tag,
                tag_view=tag_view,
                album_count=album_count,
                selected="",
                base_url="/_/search",
                sort="name",
            )

    @app.get("/", defaults={"path": ""})
    @app.get("/<path:path>")
    def browse(path):
        if path.startswith("_/"):
            abort(404)
        if path.endswith("/"):
            return redirect(viewer_url(path.rstrip("/")), code=308)
        with repository.connect() as db:
            selected = ""
            node = lookup_node(db, path)
            if not path and not node and repository.state()["synced_at"] is None:
                return render_template("setup.html", site={"name": "LBX"})
            if not node:
                parent, _, selected = path.rpartition("/")
                node = lookup_node(db, parent)
                if not node or node["kind"] != "album":
                    abort(404)
                if not db.execute(
                    "SELECT 1 FROM media WHERE album=? AND filename=?", (node["path"], selected)
                ).fetchone():
                    abort(404)
            if not node["enabled"]:
                abort(404)
            if not can_view(node, g.labels):
                abort(403)
            canonical_path = node["path"] + ("/" + selected if selected else "")
            if path != canonical_path:
                return redirect(viewer_url(canonical_path), code=308)
            current = node_dict(node)
            page = max(1, min(1_000_000, request.args.get("page", 1, type=int)))
            if not path:
                return home(db, common(db, visible_collections(db)), current, page)
            sort = request.args.get("sort", node["sort_order"])
            if sort not in SORTS:
                sort = node["sort_order"]
            direction = "DESC" if sort.endswith(":rev") else "ASC"
            field = {
                "name": "m.filename COLLATE NOCASE",
                "mtime": "m.mtime",
                "taken": "coalesce(v.taken,json_extract(s.metadata,'$.taken'),strftime('%Y-%m-%dT%H:%M:%S',m.mtime,'unixepoch'))",
            }[sort.split(":")[0]]
            order = f"{field} {direction},m.filename {direction}"
            photos, albums, folders, total = [], [], [], 0
            if node["kind"] == "album":
                total = db.execute("SELECT count(*) FROM media WHERE album=?", (node["path"],)).fetchone()[0]
                if selected:
                    position = db.execute(
                        f"""SELECT position FROM (SELECT m.filename,row_number() OVER(ORDER BY {order}) AS position
                        {MEDIA_FROM} WHERE m.album=?) WHERE filename=?""",
                        (node["path"], selected),
                    ).fetchone()[0]
                    page = (position - 1) // PAGE_SIZE + 1
                rows = db.execute(
                    f"SELECT {MEDIA_COLUMNS}{MEDIA_FROM} WHERE m.album=? ORDER BY {order} LIMIT ? OFFSET ?",
                    (node["path"], PAGE_SIZE, (page - 1) * PAGE_SIZE),
                ).fetchall()
                photos = photo_page(rows, page)
                if request.args.get("tiles") == "1":
                    return photo_batch(db, photos, current["grid"], page, total)
                if node["title_photo"]:
                    # The banner can be outside the current batch.
                    banner = db.execute(
                        "SELECT s.public_id FROM media m JOIN sources s ON s.hash=m.source_hash "
                        "WHERE m.album=? AND m.filename=?",
                        (node["path"], node["title_photo"]),
                    ).fetchone()
                    if banner:
                        current["banner_url"] = "/_/m/" + banner["public_id"]
                view = "album"
            collections = visible_collections(db)
            totals = {}
            if node["kind"] == "folder":
                if path not in collections:
                    abort(404)
                children = f"""FROM nodes n WHERE n.parent=? AND {allowed_sql()}
                    AND (n.kind='album' OR n.path IN (SELECT value FROM json_each(?)))"""
                params = (path, canonical(g.labels), canonical(list(collections)))
                totals = dict(db.execute("SELECT n.kind, count(*) " + children + " GROUP BY n.kind", params))
                total = sum(totals.values())
                rows = db.execute(
                    "SELECT n.* " + children + " ORDER BY n.kind DESC,n.path LIMIT ? OFFSET ?",
                    (*params, CARD_PAGE_SIZE, (page - 1) * CARD_PAGE_SIZE),
                ).fetchall()
                folders = cards(db, [node_dict(r) for r in rows if r["kind"] == "folder"])
                albums = cards(db, [node_dict(r) for r in rows if r["kind"] == "album"])
                if request.args.get("tiles") == "1":
                    return card_batch(db, page, total, collections=folders, albums=albums)
                # Enter should reach an album even when the first batch is all subfolders.
                if totals.get("album") and not albums:
                    query, arguments = album_sql({"parent": path})
                    current["first_album"] = content_url(db.execute(query + " LIMIT 1", arguments).fetchone()["path"])
                view = "folder"
            context = common(db, collections)
            navigate(db, current, collections, context["revision"])
            crumbs, parent = [], node["parent"]
            while parent is not None:
                ancestor = db.execute("SELECT * FROM nodes WHERE path=?", (parent,)).fetchone()
                crumbs.append(node_dict(ancestor))
                parent = ancestor["parent"]
            limit = PAGE_SIZE if view == "album" else CARD_PAGE_SIZE
            return render_template(
                "gallery.html",
                **context,
                view=view,
                node=current,
                grid=current["grid"],
                breadcrumbs=list(reversed(crumbs)),
                folders=folders,
                albums=albums,
                totals=totals,
                card_count=total if view == "folder" else 0,
                photos=photos,
                total=total,
                page=page,
                pages=max(1, (total + limit - 1) // limit),
                query="",
                tag="",
                selected=selected,
                base_url=current["url"],
                sort=sort,
            )

    @app.errorhandler(HTTPException)
    @app.errorhandler(LBXError)
    def error(exc):
        code = 409 if isinstance(exc, Conflict) else 400 if isinstance(exc, LBXError) else exc.code
        message = str(exc) if isinstance(exc, LBXError) else exc.description
        if request.path.startswith("/_/api/"):
            return jsonify(error=message), code
        return render_template(
            "error.html",
            code=code,
            message=message,
            site=json.loads(repository.state()["site"]) or {"name": "LBX"},
            next_path=unlock_target() if request.endpoint == "unlock" else viewer_url(),
        ), code

    return app
