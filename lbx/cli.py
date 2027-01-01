import argparse
import json
import os
import secrets
import sys
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import __version__, profiles
from .conversion import DEFAULT_JOBS, convert_batch
from .credentials import owner_command
from .db import Repository
from .images import DEFAULT_MAX_SIZE, MAX_SIZE_LIMIT, MAX_UPLOAD_BYTES, SIZES, cache_formats
from .library import (
    DEFAULT_HIDDEN,
    EXTENSIONS,
    MAX_THUMBNAIL_SIZE,
    MIN_THUMBNAIL_SIZE,
    LibraryValidationError,
    inventory,
    scan,
    scan_inventory,
    validate_manifest,
)
from .progress import ProgressDisplay, ProgressEvent, byte_size, quantity
from .storage import S3Layout, storage_from_environment
from .tree import album_counts, print_inventory, print_published, published_report, visibility
from .urls import LOOPBACK_HOSTS, parse_server_url, server_origin
from .util import LBXError, canonical, new_identity, read_json
from .video_settings import album_videos
from .video_sync import sync_videos, video_jobs

DEFAULT_PORT = 8001


def initialize(root, *, name="My photographs", author="", library=None, server=None):
    root = Path(root).resolve()
    manifest_path = root / "manifest.json"
    if profiles.manifest_id(root):
        raise LBXError(f"Already initialized: {root}. Restore the private profile from backup if missing")
    if (root / ".lbx").exists():
        raise LBXError(f"Already initialized: {root}. Check the existing .lbx directory")
    if manifest_path.exists():
        manifest = read_json(manifest_path)
        try:
            validate_manifest(manifest, root=True, album=False)
        except LBXError as exc:
            raise LBXError(f"{manifest_path}: {exc}") from exc
    else:
        manifest = {
            "version": "1",
            "default_hidden": DEFAULT_HIDDEN,
            "name": name,
            "author": author,
            "title": name,
            "max_size": DEFAULT_MAX_SIZE,
            "sort_order": "taken",
            "filter": ["include:*"],
        }
    profile = dict(
        new_identity(),
        api_key=secrets.token_urlsafe(32),
        server=server or f"http://127.0.0.1:{DEFAULT_PORT}",
        access={},
    )
    path = profiles.install(root, manifest, profile)
    if library:
        profiles.register(profile["site_id"], library, root)
    return path


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # An owner request carries a bearer credential and may contain a snapshot.
        return None


urlopen = build_opener(NoRedirects).open


class Client:
    def __init__(self, server, api_key, *, allow_http=False):
        parsed = parse_server_url(server)
        if parsed.scheme == "http" and parsed.hostname not in LOOPBACK_HOSTS and not allow_http:
            raise LBXError("Remote sync requires HTTPS. For a trusted development network, use --allow-insecure-http")
        self.server = parsed.geturl()
        self.api_key = api_key

    def request(self, method, endpoint, value=None, *, raw=None):
        body = raw if raw is not None else canonical(value).encode() if value is not None else None
        request = Request(
            self.server + "/_/api/v1/" + endpoint,
            data=body,
            method=method,
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Content-Type": "application/octet-stream" if raw is not None else "application/json",
            },
        )
        try:
            with urlopen(request, timeout=180) as response:
                result = json.load(response)
        except HTTPError as exc:
            try:
                message = json.load(exc).get("error", str(exc))
            except (ValueError, AttributeError):
                message = f"HTTP {exc.code}"
            raise LBXError(message) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise LBXError(f"Cannot reach {self.server}: {exc}") from exc
        except ValueError as exc:
            raise LBXError(f"Invalid response from {self.server}: expected JSON") from exc
        if not isinstance(result, dict):
            raise LBXError(f"Invalid response from {self.server}: expected a JSON object")
        return result


def client_for(args, credentials):
    return Client(
        args.server or os.getenv("LBX_SERVER") or credentials["server"],
        os.getenv("LBX_API_KEY") or credentials["api_key"],
        allow_http=getattr(args, "allow_insecure_http", False),
    )


def remote_report(args, endpoint="catalog"):
    origin = server_origin(args.remote)
    token = os.getenv("LBX_API_KEY")
    expected = None
    if not token:
        matches = [profile for _, profile in profiles.mounted_libraries() if profile and profile["server"] == origin]
        if len(matches) != 1:
            raise LBXError("Mount one registered library for this server or supply LBX_API_KEY")
        profile = matches[0]
        expected = profile["site_id"]
        token = profile["api_key"]
    report = Client(origin, token).request("GET", endpoint)
    if expected and report.get("site_id") != expected and report.get("revision"):
        raise LBXError("Published library identity differs from the registration")
    return report


def sync_library(args):
    if args.apply and (not args.prune or args.dry_run):
        raise LBXError("Use --apply only with --prune and without --dry-run")
    if args.prune and not args.apply:
        args.dry_run = True
    with ProgressDisplay(enabled=not args.no_progress, compact=not args.verbose) as progress:
        result = _sync_library(args, progress)
    print(result)


def job_count(value):
    count = int(value)
    if count < 1:
        raise argparse.ArgumentTypeError("Specify at least one conversion worker")
    return count


def upload_size(uploads, display_size, dry_run, progress, jobs):
    if display_size is not None:
        # A real sync encodes each JPEG only once, as the server needs it.
        if dry_run:
            return convert_batch(uploads, display_size, jobs, progress, phase="Sizing JPEGs")
        return None
    total = 0
    for _, photo in uploads:
        size = photo.stat().st_size
        if not dry_run and size > MAX_UPLOAD_BYTES:
            raise LBXError(f"{photo} exceeds the 128 MiB upload limit")
        total += size
    return total


def send_uploads(client, uploads, bound, total_bytes, progress, args, *, preview_site=None):
    def send(master, photo, sha, payload):
        if args.verbose:
            progress.clear()
            print(f"Uploading {photo}", file=sys.stderr)
        endpoint = "sources/" + sha
        options = {}
        if bound is not None:
            options.update(master=master, max_size=bound)
        if preview_site is not None:
            options.update(cap=preview_site.get("max_size", 0), fmt=cache_formats(preview_site))
        if options:
            endpoint += "?" + urlencode(options, doseq=True)
        try:
            client.request("PUT", endpoint, raw=payload)
        except (LBXError, OSError) as exc:
            raise LBXError(f"{photo}: upload failed: {exc}") from exc

    if bound is not None:
        sent = convert_batch(uploads, bound, args.jobs, progress, phase="Uploading", on_ready=send)
        if args.verbose:
            print(f"Uploaded display JPEGs: {byte_size(sent)} ({sent:,} bytes)")
        return

    sent = 0
    for index, (master, photo) in enumerate(uploads):
        progress(
            ProgressEvent(
                "Uploading", index, len(uploads), sent, total_bytes, detail="" if args.verbose else photo.name
            )
        )
        try:
            payload = photo.read_bytes()
        except OSError as exc:
            raise LBXError(f"{photo}: upload failed: {exc}") from exc
        send(master, photo, master, payload)
        sent += len(payload)
        del payload
    progress(ProgressEvent("Uploading", len(uploads), len(uploads), sent, total_bytes, finished=True))


def report_album_changes(plan, snapshot, progress, *, detailed):
    for field, action in (("disabled_albums", "hide"), ("enabled_albums", "show")):
        paths = plan.get(field)
        if not paths or (action == "show" and not detailed):
            continue
        progress.clear()
        changed = set(paths)
        photos = sum(item["album"] in changed for item in snapshot["media"])
        prefix = "Warning: this" if action == "hide" else "This"
        counts = album_counts(len(paths), photos, mixed="video" in snapshot["site"])
        message = f"{prefix} sync would {action} {counts}."
        if detailed:
            print(message, file=sys.stderr)
            states = {node["path"]: visibility(node) for node in snapshot["nodes"]}
            for path in paths:
                print(f"  {path}  {states[path]}", file=sys.stderr)
        else:
            print(message, "Use --dry-run to review paths before syncing.", file=sys.stderr)


def report_trash(trash):
    for path in trash["collections"]:
        print(f"  Collection  {path}/")
    for path, count in sorted(trash["albums"].items()):
        print(f"  Album  {path}  ({quantity(count, 'file')})")
    for path in trash["files"]:
        print(f"  File  {path}")
    print(f"Trash · ~{byte_size(trash['bytes'])} of uploads losing their last live reference.")
    print("The server retains filenames, metadata and uploads for removed or replaced media.")


def report_video_access(snapshot, *, verbose):
    by_album = Counter(item["album"] for item in snapshot["media"] if "video" in item)
    settings = album_videos(snapshot["site"], snapshot["nodes"])
    states = {node["path"]: visibility(node).lower() for node in snapshot["nodes"]}
    totals = Counter()
    for path, count in by_album.items():
        totals[states[path]] += count
    print("Video access after sync: " + " · ".join(f"{totals[key]} {key}" for key in ("public", "private", "hidden")))
    if verbose:
        for path, count in sorted(by_album.items()):
            mode = settings[path]["upload_mode"]
            print(f"  {count:>4}  {states[path]:<8}  {mode:<8}  {path}")


def _sync_library(args, progress):
    credentials = args.profile
    snapshot, files, warnings = scan(
        args.root, credentials, rehash=args.rehash, cache=not args.dry_run, progress=progress
    )
    if warnings:
        progress.clear()
        if args.verbose or args.dry_run:
            for warning in warnings:
                print(f"Warning: {warning}", file=sys.stderr)
        else:
            count = len(warnings)
            print(
                f"{count} warning{'s' if count != 1 else ''}. Use sync --verbose or doctor for details.",
                file=sys.stderr,
            )
    client = client_for(args, credentials)
    progress.message("Checking server inventory...")
    plan = client.request("POST", "sync/negotiate", snapshot)
    if "video" in snapshot["site"] and "video_uploads" not in plan:
        raise LBXError("The server does not support video uploads. Upgrade it before syncing.")
    if not plan.get("video_overrides") and any("video" in node for node in snapshot["nodes"]):
        raise LBXError("Upgrade the server to support per-album video settings before syncing.")
    display = snapshot["site"].get("upload_mode") == "display"
    bound = snapshot["site"]["max_size"] if display else None
    if display and plan.get("upload_mode") != "display":
        raise LBXError("The server does not support display uploads. Upgrade it before syncing.")
    if plan.get("mode_changed"):
        progress.clear()
        print(
            f"Switching to {plan['upload_mode']} uploads. Previous uploads stay on the server even with --prune.",
            file=sys.stderr,
        )
    detailed = args.dry_run or args.verbose
    if detailed:
        progress.clear()
        print(f"Server  {client.server} · revision {plan['revision']}", flush=True)
    report_album_changes(plan, snapshot, progress, detailed=detailed)
    removals = plan["remove"] or plan["remove_nodes"]
    if (removals or plan["update"]) and "trash" not in plan:
        raise LBXError("Upgrade the server to retain removed or replaced media in trash before syncing.")
    jobs = video_jobs(snapshot, plan.get("video_uploads", ()))
    uploads = [(h, files[h]) for h in plan["missing"]]
    total_bytes = upload_size(uploads, bound, args.dry_run, progress, args.jobs)
    if detailed or removals:
        progress.clear()
        counts = [quantity(plan["albums"], "album"), quantity(plan["photos"], "photograph")]
        if "videos" in plan:
            counts.append(quantity(plan["videos"], "video"))
        counts.append(quantity(len(uploads) + len(plan.get("video_uploads", [])), "source upload"))
        print(" · ".join(counts))
        if plan.get("videos"):
            report_video_access(snapshot, verbose=args.verbose)
        if jobs:
            backups = sum(kind == "original" for outputs in jobs.values() for kind, *_ in outputs)
            print(f"Video uploads: {quantity(len(jobs), 'distinct clip')} · {quantity(backups, 'original backup')}")
            print("Use estimate --video for storage estimates.")
        unit = "media file" if "videos" in plan or plan.get("removed_videos") else "photograph"
        print(
            f"+{plan['add']:,} new · {quantity(plan['update'], 'changed file')} · "
            f"-{quantity(plan['remove'], unit)} / -{quantity(plan['remove_nodes'], 'directory', 'directories')}"
        )
        if display:
            label = "Photo" if "videos" in plan else "Full"
            print(f"Display uploads: JPEG, longest edge up to {bound} px. {label} originals stay local.")
            if uploads:
                print(f"Conversion workers: {min(args.jobs, len(uploads))}")
        if total_bytes is not None:
            kind = "Display JPEGs" if display else ("Photo originals" if jobs else "Originals")
            print(f"{kind} to upload: {byte_size(total_bytes)} ({total_bytes:,} bytes)")
        if not jobs and total_bytes is not None and "retained_source_bytes" in plan:
            projected = plan["retained_source_bytes"] + total_bytes
            kind = "sources" if display or plan.get("mode_changed") or "videos" in plan else "originals"
            print(f"Server {kind} after sync: {byte_size(projected)} ({projected:,} bytes)")
        if plan.get("trash") and detailed:
            report_trash(plan["trash"])
    if args.dry_run:
        if removals:
            return "Preview only. Use sync --prune --apply to publish the full sync including removals."
        if args.prune:
            return "Preview only. No removals. Use sync to publish."
        return "Dry run: the server was not changed."
    if removals and not args.apply:
        raise LBXError("Content would be removed. Preview with sync --prune and confirm with sync --prune --apply")
    if plan["unchanged"]:
        return f"Already up to date (revision {plan['revision']})."
    if uploads:
        preview_site = snapshot["site"] if plan.get("prewarm") else None
        send_uploads(client, uploads, bound, total_bytes, progress, args, preview_site=preview_site)
    if jobs:
        sync_videos(client, args.root, files, jobs, progress, args.verbose)
    progress.message("Publishing metadata...")
    result = client.request(
        "POST", "sync/commit", {"snapshot": snapshot, "revision": plan["revision"], "prune": args.apply}
    )
    return f"Synced. Server revision {result['revision']}."


def doctor_library(args):
    with ProgressDisplay(enabled=not args.no_progress) as progress:
        credentials = args.profile
        tree = inventory(args.root, credentials, progress=progress)
        snapshot, files, warnings = scan_inventory(tree, credentials, rehash=True, progress=progress)
        if args.verify_images:
            from .images import inspect_image

            errors, images = [], []
            for photo in files.values():
                if photo.suffix.lower() not in EXTENSIONS:
                    continue
                try:
                    images.append((photo, photo.stat().st_size))
                except OSError as exc:
                    errors.append(f"{photo}: {exc}")
            if errors:
                raise LibraryValidationError(errors, warnings)
            total_bytes = sum(size for _, size in images)
            verified_files = verified_bytes = 0
            progress(ProgressEvent("Verifying", total=len(images), bytes_total=total_bytes))
            for photo, size in images:
                progress(
                    ProgressEvent(
                        "Verifying", verified_files, len(images), verified_bytes, total_bytes, detail=photo.name
                    )
                )
                try:
                    with photo.open("rb") as stream:
                        inspect_image(stream)
                except (LBXError, OSError) as exc:
                    errors.append(f"{photo}: {exc}")
                else:
                    verified_files += 1
                    verified_bytes += size
                    progress(
                        ProgressEvent(
                            "Verifying", verified_files, len(images), verified_bytes, total_bytes, detail=photo.name
                        )
                    )
            if errors:
                raise LibraryValidationError(errors, warnings)
            progress(
                ProgressEvent("Verifying", verified_files, len(images), verified_bytes, total_bytes, finished=True)
            )
        for warning in warnings:
            print(f"Warning: {warning}")
        print_inventory(tree, credentials, summary=True)
        unit = "media files" if tree.videos else "photographs"
        print(
            f"Library valid: {len(snapshot['nodes'])} directories, {len(snapshot['media'])} {unit}, {len(files)} unique sources."
        )


def serve(args):
    from werkzeug.serving import WSGIRequestHandler

    from .web import create_app

    class QuietSyncHandler(WSGIRequestHandler):
        def log_request(self, code="-", size="-"):
            # A first sync can issue tens of thousands of successful PUTs.
            if str(code).startswith("2") and self.path.startswith(
                ("/_/api/v1/sync/", "/_/api/v1/sources/", "/_/api/v1/videos/")
            ):
                return
            super().log_request(code, size)

    token = os.getenv("LBX_API_KEY", "")
    if getattr(args, "profile", None):
        token = args.profile["api_key"]
    if not token:
        raise LBXError("Set LBX_API_KEY or select a library by name or --root to enable owner sync")
    if len(token) < 32:
        raise LBXError("Use an owner API key of at least 32 characters")
    data_dir = args.data.resolve()
    for parent in (data_dir, *data_dir.parents):
        if profiles.manifest_id(parent) or (parent / ".lbx").is_dir():
            raise LBXError(
                f"--data points inside the master photo library: {parent}\n"
                "It stores the server database and uploaded copies; it does not select photos to serve.\n"
                "Choose a separate directory outside the photo tree, then sync to the running server."
            )
    app = create_app(data_dir, api_key=token)
    print(f"Server data directory: {data_dir}", flush=True)
    if app.extensions["lbx"].state()["synced_at"] is None:
        print(
            "No library has been synced to this server yet. Keep it running, then run "
            "lbx sync <master-library> in another terminal.",
            flush=True,
        )
    app.run(
        host=args.host,
        port=args.port,
        threaded=True,
        use_reloader=False,
        debug=False,
        request_handler=WSGIRequestHandler if args.verbose else QuietSyncHandler,
    )


def parser():
    result = argparse.ArgumentParser(
        prog="lbx",
        usage="%(prog)s [-h] [LIBRARY | --root DIR | --server URL] COMMAND ...",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="""Publish a photo directory as a self-hosted gallery.

Keep photos in leaf albums and set library defaults in the root manifest.json.
Albums start hidden. Use access show to choose which ones to show.
Run serve with a separate data directory. Preview changes with sync --dry-run
on the master computer, then run sync to publish.

Select a named master (lbx my-photos tree), pass --root DIR or run inside
the master. Use lbx library add to register an existing library.""",
        epilog="Run 'lbx help COMMAND' for details, for example 'lbx my-photos help sync'.",
    )
    result.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    selection = result.add_mutually_exclusive_group()
    selection.add_argument("--server", dest="remote", metavar="URL", help="Read the published library")
    selection.add_argument("--root", dest="master", metavar="DIR", help="Master library directory")
    selection.add_argument("--library", dest="library_name", help="Registered library name")
    commands = result.add_subparsers(
        prog=result.prog, dest="command", required=True, metavar="COMMAND", help=argparse.SUPPRESS
    )
    help_command = commands.add_parser("help", description="Show general help or help for a command.")
    help_command.add_argument("topic", nargs="*", metavar="COMMAND", help="For example, sync or access grant")

    # Register each command and its help together. argparse's default
    # subparser listing puts every command in a single positional group.
    groups = {}

    def group(title):
        entries = groups[title] = []

        def add(name, summary, **options):
            entries.append((name, summary))
            options.setdefault("description", summary + ".")
            return commands.add_parser(name, **options)

        return add

    setup = group("Set up and edit")
    inspect = group("Inspect and plan")
    publish = group("Publish and serve")
    sharing = group("Manage access and share")
    maintain = group("Maintain the server")

    def library_arguments(command, required=False):
        command.add_argument("root", type=Path, nargs=None if required else "?", help="Master library directory")

    def remote_arguments(command):
        command.add_argument("--server", help="Server URL (or LBX_SERVER / private profile)")
        command.add_argument(
            "--allow-insecure-http", action="store_true", help="Allow HTTP to a remote development server"
        )

    demo = setup("demo", "Try the bundled gallery locally")
    demo.add_argument("--directory", type=Path, default=Path(".demo"))
    demo.add_argument("--no-serve", action="store_true", help="Prepare the demo without starting the server")

    init = setup("init", "Initialize a master library and private profile")
    library_arguments(init, required=True)
    init.add_argument("--library", help="Give the library a local name")
    init.add_argument("--server", help="Server origin, e.g. https://photos.example.org")
    init.add_argument("--name", default="My photographs")
    init.add_argument("--author", default="")

    library = setup("library", "Name, migrate or update local libraries")
    operations = library.add_subparsers(dest="operation", required=True)
    operations.add_parser("list", help="Show names, master paths and servers")
    for operation in ("add", "set"):
        cmd = operations.add_parser(
            operation, help="Register a master" if operation == "add" else "Update paths or URL"
        )
        cmd.add_argument("name")
        cmd.add_argument("--root", type=Path, required=operation == "add")
        cmd.add_argument("--server", help="Set the server URL in the master’s .lbx/config.json")
    migrate = operations.add_parser(
        "migrate",
        help="Move a home-directory profile onto the photo volume",
        description="Preview moving the keys, server and cache into the master’s .lbx directory. "
        "With --apply, verify the new profile before keeping only the name and path on this computer.",
    )
    migrate.add_argument("root", type=Path, help="Existing master directory")
    migrate.add_argument("--apply", action="store_true", help="Move the profile after checking both locations")
    rename = operations.add_parser("rename", help="Change a local name")
    rename.add_argument("name")
    rename.add_argument("new_name")
    operations.add_parser("forget", help="Remove only the registration").add_argument("name")

    sizes = ", ".join(f"{name}={bound}" for name, bound in SIZES.items())
    image_help = (
        f"Image bounds in pixels are {sizes}. The root manifest's max_size caps each bound. "
        f"Use any integer from 1 to {MAX_SIZE_LIMIT}, or 0 for no site cap in original upload mode."
    )
    album = setup(
        "album",
        "Edit the library, a collection or an album",
        description="Choose the library root for site settings, video uploads and album defaults, "
        "a collection for inherited options, or a leaf album for metadata and artwork. Select photos, videos, both or none to sync. "
        "At any level, show or hide content, choose public or private "
        "visibility and assign key names created with lbx access. "
        "Use --video to edit encoding and backup settings alone. "
        "Press Tab to complete tags and choices. Review changes before saving.",
        epilog=f"{image_help} Set thumbnail_size to {MIN_THUMBNAIL_SIZE}–{MAX_THUMBNAIL_SIZE} CSS pixels "
        "to change only the grid layout.",
    )
    album.add_argument("directory", type=Path, nargs="?", help="Library root, collection or album")
    album.add_argument(
        "--video",
        action="store_true",
        help="Edit video encoding and backup settings without changing which files sync.",
    )

    tree = inspect(
        "tree",
        "Show counts, local sizes and access, or totals with --summary",
        description="A library name or path shows the local master, including unpublished edits. "
        "Local totals include each selected photo and video before deduplication. "
        "Use tree --data DIR or lbx --server URL tree to inspect a published revision. "
        "Both views include private and hidden albums. "
        "Folder totals include descendants. Each AND group requires one active key. "
        "Use lbx album for one directory or lbx access for bulk changes.",
    )
    source = tree.add_mutually_exclusive_group()
    source.add_argument("root", type=Path, nargs="?", help="Master library to inventory without hashing files")
    source.add_argument("--data", type=Path, help="Read the SQLite database in a server data directory")
    tree.add_argument(
        "--summary", action="store_true", help="Count public, private and hidden albums and media by collection"
    )

    doctor = inspect(
        "doctor",
        "Check manifests and rehash included media",
        description="Validate the master, rehash included files, probe enabled videos and refresh the hash cache. "
        "For a quick visibility report without reading file contents, use lbx tree ROOT --summary.",
    )
    library_arguments(doctor)
    doctor.add_argument(
        "--verify-images", action="store_true", help="Decode every unique image, as the server does on upload"
    )
    doctor.add_argument("--no-progress", action="store_true", help="Hide progress output on stderr")

    video_scope = "Video trials cover all albums until a manifest sets sync, then only albums that sync videos."
    cache_mib = S3Layout.cache_bytes // 1024**2
    estimate = inspect(
        "estimate",
        "Estimate photo or video storage locally",
        description="Estimate initial photo storage and the on-demand cache on an empty server. "
        "Use sync --dry-run to preview pending uploads to an existing server. "
        f"With --video, estimate playback MP4s, selected backups and upload space. {video_scope} No sync or cache updates.",
        epilog=f"{image_help} Use --s3 --sample 0 to see placement without encoding. "
        "Set LBX_S3_PREWARM=0 to model local variants generated on demand instead of during upload.",
    )
    library_arguments(estimate)
    estimate.add_argument("--s3", action="store_true", help="Split capacity between S3 and server disk, offline")
    estimate.add_argument(
        "--s3-min-size",
        metavar="PX|sources",
        help=f"Store bounds at or above PX in S3. Use any nonnegative integer (default {S3Layout.min_size}), "
        "0 for all sizes or sources for uploads only. Implies --s3",
    )
    estimate.add_argument(
        "--s3-cache-mib", metavar="MIB", help=f"Server cache budget for S3 images (default {cache_mib}). Implies --s3"
    )
    estimate.add_argument("--video", action="store_true", help="Plan videos only using ffprobe and FFmpeg")
    estimate.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="With --video, list albums with backup overrides, file types, frame rates, clips and sample speed",
    )
    estimate.add_argument(
        "--sample",
        type=int,
        default=16,
        metavar="N",
        help="Sample N originals (default 16). Use 0 to skip conversion and measure originals only.",
    )
    estimate.add_argument("--no-progress", action="store_true", help="Hide progress output on stderr")

    benchmark = inspect(
        "benchmark",
        "Benchmark local photo or video conversion",
        description="Time local reads, hashing and display conversion on the same sample at several worker counts. "
        "Uses the root max_size (2400 if uncapped). With --video, time local MP4 encoders instead. "
        f"{video_scope} No uploads or changes to the library.",
    )
    library_arguments(benchmark)
    benchmark.add_argument(
        "--sample", type=int, default=24, metavar="N", help="Number of originals to sample (default 24)"
    )
    trial = benchmark.add_mutually_exclusive_group()
    trial.add_argument(
        "--video", action="store_true", help="Time FFmpeg on short clips with libx264 and, on macOS, VideoToolbox"
    )
    trial.add_argument(
        "-j",
        "--jobs",
        type=job_count,
        nargs="+",
        metavar="N",
        help="Worker counts to compare, e.g. 1 2 4 6 8. Always includes a serial baseline.",
    )
    benchmark.add_argument("--no-progress", action="store_true", help="Hide progress output on stderr")

    server = publish(
        "serve",
        "Run the local development server",
        prog="lbx [LIBRARY | --root DIR] serve",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Select a mounted master by local name or path to load its API key.\n"
        "On a standalone server, set LBX_API_KEY in the service environment.\n"
        "That server needs neither the master nor a local name.",
        epilog=f"""With the master mounted
  lbx my-photos serve --data ./gallery
  lbx --root ./photos serve --data ./gallery

With LBX_API_KEY set
  lbx serve --data /srv/lbx/data

With LBX_S3_BUCKET set, uploads go to S3
  LBX_S3_MIN_SIZE={S3Layout.min_size}    Store this pixel bound and larger ones in S3.
                          Use 0 for all sizes or sources for uploads only.
  LBX_S3_PREWARM=1        Prepare disk sizes on upload (default). Use 0 for
                          generation on first request.
  LBX_S3_CACHE_MIB={cache_mib}  Disk cache for S3 images. Use 0 to disable.""",
    )
    server.add_argument(
        "--data",
        type=Path,
        default=Path("data"),
        help="Server database and object directory, outside the master photo tree",
    )

    for command in (server, demo):
        command.add_argument("--host", default="127.0.0.1")
        command.add_argument(
            "--port", default=DEFAULT_PORT, type=int, help="Listen on this port (default: %(default)s)"
        )
        command.add_argument("-v", "--verbose", action="store_true", help="Also log successful sync requests")

    sync = publish(
        "sync",
        "Validate, upload missing media and publish atomically",
        description="Upload changed photos and videos selected by the applicable manifests. "
        "FFmpeg runs on the master. Retry sync to resume interrupted video uploads. "
        "Use --dry-run -v to review video access by album before publishing.",
    )
    library_arguments(sync)
    remote_arguments(sync)
    sync.add_argument(
        "-j",
        "--jobs",
        type=job_count,
        default=DEFAULT_JOBS,
        metavar="N",
        help="Parallel display JPEG conversions, also for dry runs (default %(default)s, 1 for serial)",
    )
    sync.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview album visibility, file changes and photo upload bytes without publishing",
    )
    sync.add_argument(
        "--prune", action="store_true", help="Preview the full sync including removals. Add --apply to publish"
    )
    sync.add_argument("--apply", action="store_true", help="Confirm --prune. Removed media stays in server trash")
    sync.add_argument("--rehash", action="store_true", help="Hash every file rather than trusting the local stat cache")
    sync.add_argument("--no-progress", action="store_true", help="Hide progress output on stderr")
    sync.add_argument(
        "-v", "--verbose", action="store_true", help="Show phase summaries, warnings, plan and upload paths"
    )

    status = publish("status", "Check the server revision, counts and last sync")
    library_arguments(status)
    remote_arguments(status)

    access = sharing(
        "access",
        "Show or hide content, manage keys and print invitations",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="""Run lbx access inside a master for a guided menu with Tab completion.
Albums start hidden by default. Grant keys before showing private albums.
Use lbx album to edit one directory or set default_hidden at the root.
Run sync to publish local changes.
Each private level requires one active key. A link grants access wherever
its keys work. Only list and inspect accept the read-only --server selector.""",
        epilog="""Examples
  lbx my-photos access list
  lbx --root ./photos access inspect family
  lbx --server photos.example.org access inspect 2026/rigi
  lbx my-photos access grant family 2026/hausstock 2026/rigi --apply
  lbx my-photos access show 2026/hausstock 2026/rigi --apply
  lbx my-photos access hide 2026
  lbx my-photos access share 2026/rigi --key family""",
    )
    access.set_defaults(
        key=None,
        expires=None,
        apply=False,
        server=None,
        path=None,
        subject=None,
        album=None,
        json=False,
        paths=False,
        print0=False,
        url=None,
        from0=False,
        albums=None,
    )
    actions = access.add_subparsers(dest="action")
    for action, description in (
        ("list", "List key names, status and expiry"),
        ("inspect", "Show albums for a key or explain an album's access requirements"),
        ("create", "Create a named key locally. Run sync to publish"),
        ("show", "Show albums or collections with their existing permissions"),
        ("hide", "Hide albums or collections and preserve all keys and descendant settings"),
        ("grant", "Add a local key without showing hidden albums or collections"),
        ("remove", "Remove a local key. Removing the last key hides the album or collection"),
        ("revoke", "Invalidate a key everywhere after sync. Preview unless --apply is supplied"),
        ("share", "Print an invitation to a folder, album, photo or video using local keys"),
    ):
        command = actions.add_parser(action, help=description, description=description + ".")
        if action in ("list", "inspect"):
            command.add_argument("--json", action="store_true", help="Print a machine-readable report")
        if action in ("create", "revoke", "grant", "remove"):
            command.add_argument("key", nargs="?", help="Key name. Omit to choose interactively.")
        if action in ("revoke", "grant", "remove", "show", "hide"):
            command.add_argument("--apply", action="store_true", help="Write local changes. Run sync to publish.")
        if action in ("grant", "remove", "show", "hide"):
            command.add_argument(
                "albums",
                nargs="*",
                metavar="PATH",
                help="Album or collection paths from the shell or master root. Omit for a picker.",
            )
            command.epilog = (
                "Explicit paths preview changes. A folder path edits just that folder's manifest. "
                "In the picker, type to filter. Space toggles matching albums. Ctrl-F selects a folder itself. "
                "Ctrl-A selects matching albums, Ctrl-N clears selections, Ctrl-U clears the filter, "
                "and Enter reviews the batch."
            )
            command.add_argument("--from0", action="store_true", help="Read NUL-separated paths from stdin")
        elif action == "create":
            command.add_argument(
                "--expires", type=int, metavar="DAYS", help="Positive days until expiry (default never)"
            )
        elif action == "inspect":
            command.add_argument("subject", nargs="?", help="Key name or album path")
            by = command.add_mutually_exclusive_group()
            by.add_argument("--key", action="append", help="Key name. Repeat to evaluate a combination.")
            by.add_argument("--album", help="Album path relative to the master")
            command.add_argument("--paths", action="store_true", help="Print unlocked private album paths only")
            command.add_argument("--print0", action="store_true", help="Print NUL-separated unlocked paths")
        elif action == "share":
            command.add_argument("path", nargs="?", help="Folder, album, photo or video. Omit to choose with Tab.")
            command.add_argument("--key", action="append", help="Key name. Repeat for private parent folders.")
            command.add_argument("--url", help="Public gallery URL for this invitation")
            command.epilog = "Example: lbx access share trips/norway --key friends --key guests"

    audit = maintain(
        "audit",
        "Inspect disk and S3 usage and optionally purge obsolete files",
        description="Preview cleanup against the published library. Run with the server's storage settings. "
        "With LBX_S3_BUCKET set, check the bucket, disk variants and local S3 cache. "
        "Use --purge after changing LBX_S3_MIN_SIZE to remove obsolete copies from their old locations. "
        "Pause sync before purging. All S3 uploads are preserved.",
    )
    audit.add_argument("--data", type=Path, required=True, help="Server data directory used by serve")
    audit.add_argument(
        "--purge", action="store_true", help="Delete selected files after checking live and trash uploads"
    )
    audit.add_argument(
        "--include-sources",
        action="store_true",
        help="Filesystem only. Also select unused uploads. Back up originals first",
    )
    audit.add_argument("-v", "--verbose", action="store_true", help="List obsolete files and their sizes")
    backup = maintain("backup", "Back up SQLite (copy media storage separately)")
    backup.add_argument("--data", type=Path, default=Path("data"))
    backup.add_argument("--output", type=Path, required=True)
    width = max(map(len, commands.choices))
    for title, entries in groups.items():
        listing = "\n".join(f"  {name:<{width}}  {summary}" for name, summary in entries)
        result.description += f"\n\n{title}\n{listing}"
    result.set_defaults(commands=tuple(commands.choices))
    return result


def parse_command(cli, argv):
    if argv and not argv[0].startswith("-") and argv[0] not in cli.get_default("commands"):
        argv = ["--library", *argv]
    return cli.parse_args(argv)


def main(argv=None):
    cli = parser()
    args = parse_command(cli, sys.argv[1:] if argv is None else argv)
    if args.command == "help":
        # Let argparse render the same help as -h, even with an unmounted master.
        parse_command(cli, [*args.topic, "--help"])
        return 0
    try:
        profiles.select(args)
        if args.command == "library":
            profiles.manage(args)
        elif args.command == "init":
            if args.library:
                profiles.check_name(args.library, args.commands)
            path = initialize(
                args.root,
                name=args.name,
                author=args.author,
                library=args.library,
                server=server_origin(args.server) if args.server else None,
            )

            def hint(command):
                return owner_command(command, args.root, args.library)

            print(
                f"Library initialized: {args.root}\nPrivate profile: {path}\n"
                "Include the hidden .lbx directory in private backups.\n"
                f"Check the layout with {hint('doctor')}\n"
                f"Albums start hidden by default. Choose albums with {hint('access')} show\n"
                "For a local server, choose a data directory outside the photo tree.\n"
                f"  {hint('serve')} --data ./data\n"
                "Then publish from another terminal.\n"
                f"  {hint('sync')}"
            )
        elif args.command == "album":
            from .album import edit_album

            edit_album(args.directory, library_name=args.library_name, video_only=args.video)
        elif args.command in ("estimate", "benchmark"):
            layout = None
            if args.command == "estimate" and (
                args.s3 or args.s3_min_size is not None or args.s3_cache_mib is not None or os.getenv("LBX_S3_BUCKET")
            ):
                layout = S3Layout.from_environment(min_size=args.s3_min_size, cache_mib=args.s3_cache_mib)
            with ProgressDisplay(enabled=not args.no_progress, compact=True) as progress:
                if args.video:
                    from .video import plan_videos

                    plan_videos(
                        args.root,
                        args.profile,
                        args.sample,
                        progress,
                        benchmark=args.command == "benchmark",
                        verbose=getattr(args, "verbose", False),
                        layout=layout,
                    )
                elif args.command == "estimate":
                    from .estimate import estimate_library

                    if args.verbose:
                        raise LBXError("Use --verbose with --video to list individual clips")
                    estimate_library(args.root, args.profile, args.sample, progress, layout=layout)
                else:
                    from .benchmark import benchmark_library

                    benchmark_library(args.root, args.profile, args.sample, args.jobs, progress)
        elif args.command == "sync":
            sync_library(args)
        elif args.command == "doctor":
            doctor_library(args)
        elif args.command == "tree":
            if args.remote or args.data:
                report = remote_report(args) if args.remote else published_report(args.data)
                print_published(report, summary=args.summary)
            else:
                credentials = args.profile
                with ProgressDisplay(compact=True) as progress:
                    tree = inventory(args.root, credentials, progress=progress)
                print_inventory(tree, credentials, summary=args.summary)
        elif args.command == "status":
            report = (
                remote_report(args, "status")
                if args.remote
                else client_for(args, args.profile).request("GET", "status")
            )
            print(json.dumps(report, indent=2))
        elif args.command == "serve":
            serve(args)
        elif args.command == "demo":
            from .demo import prepare_demo

            host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
            server = f"http://{'[' + host + ']' if ':' in host else host}:{args.port}"
            credentials = prepare_demo(args.directory, server=server)
            print(f"Demo ready: {args.directory.resolve()}\nExplore {server}")
            if not args.no_serve:
                args.data = args.directory / "server"
                args.profile = read_json(credentials)
                serve(args)
        elif args.command == "access":
            from .sharing import manage_access

            manage_access(args, remote_report(args) if args.remote else None)
        elif args.command == "audit":
            from .audit import audit

            audit(args.data, purge=args.purge, include_sources=args.include_sources, verbose=args.verbose)
        elif args.command == "backup":
            Repository(args.data, storage_from_environment(args.data)).backup(args.output)
            print(
                f"Consistent metadata backup: {args.output}\nAlso back up the object store and the master, including .lbx/config.json."
            )
    except (EOFError, KeyboardInterrupt):
        if args.command != "access":
            raise
        print("lbx: Cancelled.", file=sys.stderr)
        return 1
    except (LBXError, OSError, KeyError) as exc:
        print(f"lbx: {exc}", file=sys.stderr)
        return 1
    return 0


def serve_main():
    sys.exit(main(["serve", *sys.argv[1:]]))
