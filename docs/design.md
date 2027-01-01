# LBX design

## Architecture

Each server publishes one library. An owner can manage several libraries
from the same computer. The master filesystem holds photos and JSON
manifests. A private profile holds the identity secret and access keys.
The CLI validates the master, negotiates missing sources, uploads them
and publishes a complete revision of the metadata and access rules.

Flask renders pages and serves the JavaScript lightbox. SQLite holds
metadata and FTS5 indexes. Filesystem or private S3 storage holds immutable
sources and regenerable derivatives. Pillow handles image processing.
The [server bundle and image](deployment.md#versioned-builds-and-offline-installation)
use the runtime dependencies locked in `uv.lock`.

## Selecting a library

Each master contains a [private profile](../README.md#name-a-library)
in `.lbx/config.json`. The root manifest and profile must agree on the
nonsecret `site_id`. The profile holds the identity secret, owner API key,
viewer keys and server origin. The disposable `.lbx/hash-cache.json`
holds local stat stamps, content hashes, video properties and embedded captions.

A local name maps to a master path on one computer. The directory containing
the mapping is named after the expected `site_id`. Named commands check it
before using that path. A master selected by path works independently of
local names, including after a restore on another computer.

| CLI selection | Data source | Available operations |
| --- | --- | --- |
| Name, `--root DIR` or discovery inside the master | Master files | Inspect, edit and publish |
| `--server URL` | Authenticated owner API | Read `status`, `tree`, `access list` and `access inspect` |
| `--data DIR` on the server | Local database and objects | Run `serve`, `tree`, `audit` and `backup` |

A remote report uses `LBX_API_KEY` when supplied. Otherwise it requires
one mounted, registered master matching the requested server origin.
Editing permissions requires the master. Only `sync` publishes those edits.
A backup of the master including `.lbx/config.json` can rebuild the server.

## Design decisions

| Question | Implemented decision |
| --- | --- |
| Stable media IDs after restore or move | Truncated 144-bit HMAC-SHA256 of source SHA-256, using the identity secret from the private profile. Identity travels to the authenticated server, not to viewers. |
| Precious server state | All content and sharing authorization can be rebuilt from the master tree including its private profile. Sessions are expendable. No view statistics are collected. |
| Access tokens in manifests | `access` contains key names only. Raw tokens stay in the private profile. The server receives SHA-256 token hashes and expiry times. |
| Private image URL behavior | Every image route checks current authorization. No unlisted bypass and no hash-addressed public endpoint. |
| Arbitrarily nested privacy | Every private node on the path adds a required group. Each group requires one active key. Public descendants do not cancel private ancestors. |
| Default filter | `include:*`; globs are case-sensitive and match the filename, not the relative path. Child rules run first, then parent rules; first match wins. |
| Incremental sync | Client always scans the tree; `(size, mtime_ns, ctime_ns)` caches SHA-256 locally. The server revision detects competing publication, not local changes. `--rehash` verifies every file. |
| Deletion | Compare the complete local snapshot to server metadata. Preview with `--prune` and publish with `--prune --apply`. The server preserves old media references in trash. |
| Blob deduplication | `sources` is keyed by source hash; many `media` rows reference one source. Derivative keys are separate and derived from hash, output bound, format, and pipeline version. |
| FTS schema | A real `media.search_text` column backs an external-content FTS5 table with insert/update/delete triggers in the same transaction. |
| Filename collision | Photo page URLs retain the complete filename, including extension; `(album, filename)` is unique. |
| Internationalized text | Text or objects keyed by language, nested under `media[filename]`. No delimiter parsing or duplicate `captions` keys. Duplicate JSON keys are rejected. |
| Maximum size | `max_size` caps delivered images, including downloads. Video playback has separate limits. `0` removes the site cap; this prototype's original derivative is bounded to 20,000 pixels. Raw source bytes are never served to viewers. |
| Sort values | `name`, `mtime`, `taken` and `smart` each accept `:rev`. Filename breaks ties in the same direction. |
| Storage setting | Deployment environment only. Object keys are backend-independent. No bucket names, paths, or credentials in manifests. |
| TLS | Reverse proxy using Caddy, Apache or nginx. The CLI refuses remote HTTP unless explicitly allowed for development. |
| SQLite and backup | Single transactional metadata writer with revision checks. Portable rollback journal by default, optional WAL. SQLite backup API plus immutable objects; pause sync for a consistent pair. |
| Folder text | Folders and albums share the same localized title/description representation. |

## Master tree and manifest contract

```
~/.config/lbx/libraries/<site_id>/
  config.json                     # optional local name and master path

photos/
  .lbx/
    config.json                   # private profile, mode 0600
    hash-cache.json               # rebuildable
  manifest.json                   # required root settings and site_id
  trips/
    manifest.json                 # optional folder overrides
    norway/
      manifest.json               # optional album overrides
      readme.md                   # optional Markdown description
      fjord.jpg
```

Directories contain subdirectories or selected media, never both. The
root is always a folder; other leaf directories are albums (including empty
ones). Only the root manifest is required; folder and album manifests are
optional, and album manifests can omit the title. Without local metadata,
an album has its exact directory name as the title, no description, and no
additional tags. Parent tags, access requirements, hidden ancestors, media selection,
filtering, sorting, video settings and album layout still apply. LBX ignores
names starting with a dot and rejects visible symlinks. Validation still
visits safe children of mixed directories
and siblings of invalid manifests, collecting independent errors and warnings
into one report. A failed preflight returns no partial projection and does not
hash photos, write the hash cache, or contact the server. The report identifies
each path, distinguishes blocking errors from warnings, and gives hierarchy
repair guidance. Photo-read errors and optional image-decode errors are also
collected together within their respective phases. Unsafe/unreadable branches
are reported without being followed. The top
`_` namespace and root `robots.txt` are reserved. Unknown manifest fields fail
validation so a misspelled privacy field cannot quietly become public.

The root-only boolean `default_hidden` defaults to `true`. It applies to
leaf albums with no local `hidden` field, regardless of their key groups.
The root and collections default to visible. A hidden ancestor always wins.
The scanner still processes selected media in hidden directories.

The nearest explicit `sync` list replaces the parent selection. The default
is `["photos"]`. A list can contain `"photos"` and `"videos"` at most once
each. An empty list stops traversal even when children have overrides.
Local reports mark this boundary as excluded. The snapshot omits the
excluded branch and keeps a root node even when the root selects nothing.
File filters apply within the selected types.

Root-only fields include `version` (must be `"1"`), `name` (required), `author`,
`url`, `featured_tags`, `max_size`, `cache_formats` and the photo `upload_mode`.
The `url` field is informational. Use CLI or server configuration to choose
where to sync. `max_size` is an integer from 0 to 20,000, measuring the
longest edge in pixels. In the default `"original"` upload mode, omission or
0 removes the site cap. The optional `"display"` mode requires a positive cap.
`init` writes 2400 when creating a new manifest. The root may use the ordinary
folder fields too.
`init` validates any existing root settings and adds a generated `site_id`
(32 lowercase hexadecimal digits). This field only belongs at the root.
Keep it unchanged. A missing profile requires restoring `.lbx/config.json`
from backup. LBX refuses to reinitialize a master that already has an identity.

`featured_tags` is an ordered list of distinct tag names for the home page
and Tags menu. Omit it for all visible tags in alphabetical order, or use
`[]` to hide both. Only tags on photos the viewer can access are eligible.
This setting neither assigns tags to photos nor restricts search.

The server renders menus and two-row home previews from visible collections,
featured tags and recent albums. Each section links to a full scrolling list.
Only ancestors of accessible albums appear as collections, including in
search suggestions and nested listings. This filtering happens before
pagination. Empty albums count if accessible. An otherwise accessible
non-root folder with no visible albums returns 404 on a direct visit.
The root can still show the empty library state.
Photo counts and covers exclude inaccessible albums. The tag index is cached
by published revision and active key names. Search suggestions run in
the browser using localized names of visible folders and all visible tags
included in the page. Selecting a suggestion opens the folder or an exact
tag search. A leading `#` also selects an exact tag. Submitting plain text
still runs a full-text search.

Tag results group matching photos into albums by default. Both counts use
the same access, tag and optional text filters before pagination. The album
view loads batches of 24 cards in path order. Cards show the matching count
and open the complete album. The photo view uses the continuous grid.
The browser saves an explicit switch in a one-year `lbx_tag_view` cookie
containing only `albums` or `photos`. A `view` in the URL takes priority
without changing the recipient's preference.

| Folder/album field | Default and behavior |
| --- | --- |
| `title` | Optional; exact directory name for folders/albums, root `name` otherwise. Text or language object. Case and punctuation are preserved. Not inherited. |
| `description` | Text or language object; missing or empty text falls back to local `readme.md`. Not inherited. Safe CommonMark with HTML disabled. |
| `hidden` | Defaults to `default_hidden` for albums and `false` for folders. Hiding a directory hides all its descendants. |
| `sync` | Inherited list of media types. An empty list excludes the entire subtree. |
| `visibility` | Public; private adds an access group to all descendants. |
| `access` | List of known key names. Required and nonempty when private. |
| `tags` | Sorted, deduplicated union with parent. |
| `sort_order` | Closest manifest wins. The root defaults to `taken`. See [album sort order](../README.md#album-sort-order). |
| `video` | Optional encoding and backup settings. Each field inherits independently. See [Video delivery](#video-delivery). |
| `thumbnail_shape` | `"original"` keeps photo proportions (default). `"square"` center-crops album thumbnails in the browser. The closest setting wins. |
| `thumbnail_size` | Maximum displayed width in CSS pixels, an integer from 64 to 1600 (default 320). The grid fits at least two columns and adds one in compact view. Independent of `max_size` and image generation. |
| `show_captions` | Boolean, default `true`. Show the resolved caption under each album thumbnail, shortened to one line with an ellipsis as needed. |
| `show_photo_numbers` | Boolean, default `true`. Show each photo's position in the current sort order, continuing across pages. |
| `filter` | Child rules precede effective parent rules; final implicit `include:*`. |

Both date orders use photo EXIF or video creation time first and fall
back to the master file's modification time in UTC. In between, `smart`
tries the first valid timestamp in the entry's filename. It compares
the clock values as written, to the second, without inferring a time zone.
Parsing happens on the server during sorting so two names for the same
uploaded object can sort differently. The grid, later batches and direct
links use the same order. Inferred dates stay out of stored metadata.

Each album grid option inherits independently from the closest manifest that
sets it. They apply at both grid densities. The lightbox has its own caption
and counter. Search and tag photo grids follow the root settings, including thumbnail
size, shape, captions and numbering. Numbers refer to the position in the
result set. A nested layout override affects only that part of the library.

Albums can set `aliases` (unique relative paths), `highlight_photo` for the
card, `title_photo` for a 500 px full-width banner, and `media`. Both image
fields accept an included filename, omission or null. The default card
uses the smallest filename in binary order. The default banner is absent.
The server stores the card selection in `nodes.cover` and the optional
banner filename in `nodes.title_photo`.

Media metadata is an object
keyed by filename with optional `title`, `caption`, `tags` and, for videos,
`poster_time` in seconds. Media titles and
captions accept text or language objects. Tags union with inherited album tags.
Missing media titles use the exact filename stem (only the final extension is
removed). For photo captions, LBX uses the first applicable value in this order.

1. A manifest `media[filename].caption`, including an empty string or translations.
2. IPTC `Caption-Abstract` (2:120), XMP `dc:description`, EXIF `ImageDescription`,
   then PNG `Description`.
3. XMP `dc:title`, IPTC `ObjectName` (2:5), EXIF `XPTitle`, then PNG `Title`.
4. The filename stem.

Blank embedded values are skipped. XMP language alternatives use `x-default`
or the first nonempty alternative. Embedded text is limited to 4,096 characters.
Only the selected caption enters the snapshot and search index. The lightbox
omits titles and captions equal to the filename or its stem. The full filename
remains in Details. Identical title and caption text appears once as a 16px
caption. Metadata for absent or filtered files warns. A missing explicit
cover fails validation. An existing, unfiltered file excluded by media type
keeps its local metadata. Its cover or banner selection falls back to the
default in the published snapshot.

`lbx album <directory>` edits one local manifest. The root, collections
and albums offer title, description, tags, sorting, media selection,
visibility and access. Selecting videos adds encoding and backup prompts.
Albums also offer highlight and title photos. At the root, the editor
covers site details, image limits, album layout, filters and visibility
defaults. The version stays fixed. A heading matching the old library
name follows a rename unless edited separately.

`lbx album --video <directory>` edits only the local video settings.
Enter keeps a field and `-` resets it to the inherited value. Neither
action changes which files sync.

The editor works offline. Tag prompts read suggestions from folder, album
and photo metadata in the master tree without hashing or decoding photos.
The private access prompt offers active key names from the profile.
Before initialization, names can be entered manually. `doctor` and `sync`
validate them against the profile.
After confirmation, the editor checks for concurrent changes before replacing
the manifest with an atomic write.

`tree --summary` prints visibility totals from a master inventory or a
published revision. A full `doctor` check includes the same report after
hashing. Each album and its included photos count once under the top-level
collection or the root for direct leaf albums. Hidden takes precedence over private,
then public. Private means at least one effective access requirement,
regardless of whether a matching key is currently valid.

The owner-only catalog API reads one published SQLite revision. It exposes
site ID, revision, sync time, directory hierarchy, effective access groups,
key names, expiry and photo counts. It excludes tokens, hashes and photo
metadata. Only sync publishes changes to the gallery.

`tree ROOT` shows the local hierarchy down to each excluded directory.
The inventory accumulates file counts and logical bytes for photos and
videos selected for sync. The progress display and final local reports
share these totals. Each path counts, even if two files are identical.
No additional file reads or hashes are needed. Published reports omit
master sizes since display uploads may have different lengths.

`tree --data DIR` reads one published revision directly from SQLite.
Local and published trees count album entries after filtering, include
hidden directories and show effective access groups. Each private
ancestor adds an AND requirement,
with OR between the alternatives at that level. Expiry and revocation
come from the selected library's key records.

`?lang=xx` selects a translation, then English, then the first supplied language.
Titles, descriptions, captions, and tags are escaped in HTML. All localized
media text contributes to search; album title text is included with each media
row. Album title matching also returns album cards. Search results and counts
are filtered by current authorization in SQL before pagination.

## Identity and URLs

```
/trips/norway
/trips/norway/fjord.jpg
/trips/norway?tag=travel         # step through albums matching the tag
/trips/norway?via=recent         # step through recent albums
/norway                          # alias, redirects to canonical album
/norway/fjord.jpg                # alias + filename, redirects
/_/m/<stable-source-public-id>?size=medium&fmt=jpeg
/_/raw/trips/norway/fjord.jpg?size=small
/_/search?q=mountain
/_/search?tag=travel&view=albums
/_/search?tag=travel&view=photos
/_/static/...
```

Real folders/albums take precedence over aliases; shadowed aliases warn at
sync. Alias duplicates are rejected. Album moves can retain prior paths as
aliases. Photo page paths follow their album/filename; source media IDs survive
renames and moves. Changed uploaded bytes change the source ID. Identical bytes in two
albums have the same source ID and one stored source; the media route allows
delivery if the viewer can access **any current reference** to those bytes.
Putting a photograph in a public album also makes those bytes public when
another reference is private. Deleting every reference makes its route return
404 even while the unreferenced stored object remains.

The `/_/raw/` route looks up the canonical album path and filename. It
returns an inline display variant using the same delivery code as `/_/m/`.
Missing, hidden or inaccessible entries return 404, even if another album
publishes the same bytes. The path determines the entry on this route.

Lightbox downloads use the selected album entry's filename stem and the
delivered extension (`.jpg` or `.webp`). LBX checks that exact entry against
both the media ID and the visitor's permissions. A download by ID alone
uses the ID as its filename to avoid revealing another album's filename.

Source hashes themselves are not URLs. There is no unauthenticated content-hash
route or access-control exception for embedding. Private embeds need a viewer
session. Site identity must stay constant when restoring or migrating a site;
a nonempty server rejects a different identity rather than replacing a library.

## Authentication and privacy

Owner API requests require `Authorization: Bearer <api_key>`. `init` generates
independent 256-bit API and identity secrets. Sharing tokens are 256-bit
random URL-safe values. The private profile holds the secrets, tokens and
expiry times. Manifests contain key names. Revoking a key preserves its name
so manifests still validate. Publish all local changes with `sync`.

`lbx access list` and `lbx access inspect` use the master or an authenticated
published catalog. Each private level appends a group of alternatives.
The report follows the parent chain to identify the source of each group.
A hidden ancestor blocks all access. The global `--server` selector
only accepts read-only commands.

The guided menu and explicit commands use the same permission checks.
`access show` and `access hide` set the local `hidden` flag on selected
directories. They preserve access rules and leave child manifests alone.
Showing an album requires any hidden ancestors to be included explicitly.
The picker distinguishes selecting matching albums with Space from editing
the folder itself with Ctrl-F. Both modes preview before saving. For scripts,
`--from0` accepts NUL-separated paths and `--apply` saves the changes.

On a public album, `grant` creates a private group containing just the
requested key. For private albums, `grant` and `remove` edit local groups
and preserve all parent rules. Grants leave the hidden flag unchanged.
Removing the last local key clears that group and sets `hidden` to
`true` in the same manifest. The preview resolves the proposed settings
from the root down. It lists newly hidden albums and counts their
included photos once each. After preview, LBX checks the private profile,
identity and directory inventory again. It checks each selected manifest
against the inventoried content before replacing that file atomically.
An interrupted batch lists completed and pending paths. Repeating the
command skips satisfied changes. Global revocation updates the private profile.

`lbx access share` checks local manifests, active keys and visible
destinations without hashing photos. Folder links must open at least one
album. Alias paths resolve to the canonical destination. The CLI reports
how many other private albums the supplied keys can open, then prints the
invitation locally.

Opening `?key=TOKEN` (repeat for multiple keys) validates token hashes, puts up
to 24 hashes in a signed cookie, and redirects to the URL without keys. A form
also accepts a key. The cookie is HttpOnly, SameSite=Lax, Secure over HTTPS, and
expires after 30 days. Each request checks hashes against current server keys
and expiry, so revocation applies to existing cookies. Only a trusted configured
proxy can supply forwarded scheme/host information.

Hidden content returns 404. Locked pages show a generic invitation screen;
unauthorized image IDs return 404. Listings, counts, folder covers, and search
exclude content that fails any effective access group. Responses use
`Cache-Control: private, no-store`, `Vary: Cookie`, no-referrer, noindex/nofollow,
nosniff, and a self-only content security policy. There is no external analytics,
font, or image call. `robots.txt` disallows crawling. These are crawler hints,
not authentication.

Source EXIF is inspected for camera, lens, time, and exposure settings. GPS is
not projected to viewers. Display derivatives apply orientation and strip EXIF.
Already downloaded/copied photographs cannot be revoked. Tokens in invitation
URLs can reach reverse-proxy access logs; configure the proxy not to log query
strings. The example Caddy configuration does not enable request access logs.

## Sync protocol

All operations are owner-authenticated:

```
GET  /_/api/v1/status
GET  /_/api/v1/catalog
POST /_/api/v1/sync/negotiate     # snapshot -> revision, missing hashes, storage, visibility changes, trash preview
PUT  /_/api/v1/sources/<sha256>   # raw bytes; hash and image verified before insertion
GET  /_/api/v1/videos/<sha256>    # number of bytes staged so far
PUT  /_/api/v1/videos/<sha256>    # one chunk with size, offset and optional playback key
POST /_/api/v1/sync/commit        # {snapshot, revision, prune}
```

The snapshot contains site settings, effective nodes, media references, access
key names, token hashes and expiries, and site identity. It includes each
selected directory, photo and video. Source bytes are separately
negotiated and uploaded once per distinct hash. A local stat cache avoids
rehashing unchanged media files. Include/exclude changes and ancestor metadata
changes are still discovered by every scan.

An S3 server can request local previews by returning `prewarm: true` at
negotiation. The CLI supplies the site's `cap` and one `fmt` per enabled
format on source PUTs. The server validates these hints and derives local
sizes from the same decoded image used for validation. The server alone
chooses storage placement. Missing hints leave previews to the first request.

The server validates the entire snapshot at both negotiation and commit.
Each child of a hidden folder must also be hidden. Each private group
on a parent must still be required by the child, which may narrow the
accepted keys or add further requirements. An inconsistent snapshot fails
with HTTP 400 and leaves the published revision unchanged.

The snapshot's `source_hash` is the local master's SHA-256 in both modes.
In display mode, `display_sources` maps that hash and `max_size` to the hash of
the stored JPEG. Negotiation returns missing master hashes and confirms the
upload mode. The client requires confirmation before display uploads. The client checks each missing master's hash again,
applies EXIF orientation, resizes without upscaling and flattens transparency
against the gallery background. It encodes a quality-92 JPEG with only
capture time, camera, lens and exposure fields. Captions still come from
the master or manifest. Each conversion worker prepares one JPEG at a time.

For a display PUT the URL hash identifies the JPEG bytes. Query parameters
`master` and `max_size` identify the conversion. The server checks the uploaded
hash, JPEG format and dimensions before recording the mapping. Uploads that
precede an interrupted commit remain reusable. Publication resolves the
mapping in the same transaction as the gallery update, so the database's
`media.source_hash` always references actual stored bytes. The mapping also
allows a return to an earlier cap without new uploads. Switching policies
retains previously uploaded sources and cached images.

The CLI reads embedded captions alongside hashing when a manifest omits the
caption. The local cache records the result, including a missing value. If a
hash is cached but its caption lookup is missing, the CLI reads the metadata
in a separate file-counted phase. This covers older libraries and newly removed
caption overrides without requiring a server migration or re-upload.
The discovery pass also records file sizes and stat stamps before source reads.
Hash progress counts only uncached work (or all files with `--rehash`), weighting
its percentage/ETA by bytes. Stat stamps are checked again before using a cached
hash or reading source bytes, so a file changed after inventory triggers a retry
rather than publishing stale metadata. Progress is emitted as optional events;
non-CLI callers remain silent, and the CLI renders them on stderr.
Upload totals count only distinct missing sources. Original uploads use byte
progress. Display uploads count files because encoded sizes become known
as uploads proceed. A file is credited after the
server has checked its hash, decoded it, and stored it, so the upload phase's
rate/ETA includes that work. Image verification uses its own progress phase.
Display sync and dry runs share a bounded thread pool on the master. Each
worker verifies the master's hash and prepares a JPEG. The main thread
consumes completed JPEGs in readiness order, uploading one at a time while
other workers continue converting. A slow network limits further conversion
to one pending image per worker. Any failure stops publication. A retry
reuses already accepted JPEGs. `--jobs 1` runs inline without a thread pool.

`lbx benchmark` uses the same conversion pool, including the pre-conversion
hash check, and discards each JPEG. It samples by file size like `estimate`
but takes included files directly from inventory to avoid a full deduplication
pass. It times initial reading and hashing separately. CPU cores are process
CPU seconds divided by elapsed seconds for the timed conversion. File caching,
background load and a slow server can all change the best worker count.
There is no combined ETA that assumes disk reads, decoding, and server writes
run at the same speed; each measured phase starts a fresh clock. Negotiation
and metadata publication are identified but have no fabricated percentages.

Uploads spool to temporary files, verify SHA-256 and decoding, and land as
complete objects. Source rows may exist without media references after an
interruption; viewers cannot access them. During commit, `BEGIN IMMEDIATE`
serializes writers, the revision must still match, all sources must exist, and
deletions must have explicit permission. Nodes/media are upserted, absent
references deleted, aliases/access keys replaced, and FTS triggers run in the
same transaction. Readers see the old or new projection. The revision advances
only for a changed snapshot. An unchanged retry is a no-op. A concurrent commit
returns 409 and the CLI asks the owner to retry negotiation.

The CLI validates locally before making requests. Dry runs negotiate and print
diff counts and storage totals without uploading, publishing, or updating
the local hash cache. The server reports `enabled_albums` and
`disabled_albums` for paths that are albums in both revisions and change
effective visibility. The wire format and database store the inverse
of effective `hidden` as `enabled`. The CLI warns before hiding albums.
Verbose and dry-run output shows the server URL and revision, lists the changed paths
with their new visibility, and counts the affected photos. These changes
can be published without uploading any files.

When videos need uploading the dry run projects photo uploads separately
and omits the combined storage total. The server returns `retained_source_bytes`, the sum of
recorded source sizes excluding objects that need replacement. The client
adds the sizes of distinct missing sources to project total source storage.
In display mode the dry run encodes missing JPEGs locally. If different
masters yield identical JPEG bytes, deduplication can reduce storage below
this projection. It includes interrupted uploads and sources kept after pruning.

Sync covers the whole master. The CLI refuses to remove paths by default.
Both `--dry-run` and `--prune` preview the complete sync. Only
`--prune --apply` sends `prune: true` on commit. Each invocation negotiates
a new plan. Check that the master is current before confirming removals.
The preview lists removed directories, counts files in removed albums
and names individual removals in surviving albums. It estimates bytes
losing their last live reference across all media roles. New encodings
can match an existing upload, reducing this estimate.

The commit transaction inserts one row into `trash` per removed or
replaced media path before updating the live catalog. Each row records
the publishing revision, time, reason, old album path and filename,
upload mode, modification time, title, caption, tags and source hash.
For video the source is the poster. The row also preserves playback and
optional original hashes, duration and capture time. Caption-only edits
leave trash unchanged. Viewer queries only use the live catalog.

Trash keeps the stored bytes on disk or in S3 and has no automatic expiry.
No command restores or empties trash. For manual recovery, the source
hash identifies the stored object under `sources/<first two hex digits>/<hash>`.
Display uploads contain only the display copy. Back up SQLite and the
objects together.

Start the server before running sync. `serve --data` selects the server's
SQLite/object storage directory; it does not import a master tree and must stay
outside that tree. A fresh server has no published root until its first commit,
so its homepage shows an explicit setup state instead of 404. Failed validation
leaves an existing server projection unchanged. The server and master directory
need not be on the same machine; the CLI sends the complete validated snapshot
and missing source bytes over the owner API.

The CLI uploads over HTTP even when the server is local. For images the
server performs a hash check, full image decode, metadata extraction and
storage write. Video decoding takes place on the master.

## Storage, image pipeline, and operating limits

Schema lives beside its implementation in `lbx/db.py`:
`state`, `nodes`, `aliases`, `media`, `sources`, `display_sources`, `videos`,
`video_assets`, `access_keys` and `media_fts`.
There are no irreplaceable server-generated media IDs, duplicate blob ownership,
or FTS columns drawn from unrelated tables.

The `nodes.grid` JSON column stores effective album layout settings.
Changing the grid only updates metadata. All layouts use the same image files.

```
sources/<first-two-hash-characters>/<source-hash>
variants/v1/<source-hash>/<pixel-bound>.<jpeg|webp>
```

Sources retain the exact uploaded bytes. With filesystem
storage, the server keeps a separate copy of every unique source under its data
directory; it does not reference the master files in place. Allow disk space
for these sources, SQLite, and generated variants in addition to the master
tree. Derivatives are generated on demand unless S3 prewarming prepares
the local variants during upload.

The photo estimate uses the same inventory and filters as sync without contacting
a server or updating the hash cache. Distinct lengths imply distinct sources.
For matching lengths it compares SHA-256 digests, reading bytes only on cache
misses. The initial space estimate adds a SQLite allowance of 1 MiB plus
4 KiB per photo and directory, and reserves space for the largest upload if
it exceeds the 8 MiB memory spool threshold. Metadata, indexes, journals and
filesystem allocation vary. These allowances assume one serial upload stream.

For the cache estimate, LBX sorts unique originals by byte size, divides them
into up to 16 equal-count groups and encodes the middle photo of each group
at each distinct bound in each configured format. It multiplies the measured sizes by
the corresponding group counts. Display mode first measures each sample's
upload JPEG and then uses it to generate the variants. JPEG bounds at or
above that sample's longest edge can reuse the upload in the same store.
With `--s3`, a disk variant still needs its own copy of the stripped JPEG.
Remote bounds sharing an upload contribute one entry to the local LRU
estimate. The first sync includes prewarmed variants and the final capacity
counts each of them once. SQLite, scratch space and the LRU stay on disk.
The upload scratch allowance uses the largest sampled JPEG.
`--sample N` sets the group count,
and zero skips all decoding, so display upload sizes are unavailable.
Suggested capacity adds 20% to each store's total after accounting for
every size and enabled format. It assumes an empty server and
the current size cap. Use `sync --dry-run` to preview pending uploads to
an existing server. Older cached sizes, retained originals from previous
syncs and backups can require additional space.

The display sizes are `thumb=480`, `small=800`, `medium=1600`, `large=2400`,
and `original=20000`. The effective bound is the smaller of that size and the
site cap (unless the cap is zero). No upscaling occurs. Different sizes that
resolve to the same bound share a derivative. Variants are generated on
request unless prepared at upload. Writes are atomic. Transparency is flattened to the gallery paper color.
In display mode, JPEG requests that fit the uploaded image at its current
dimensions reuse its compressed pixels. LBX removes metadata segments and
trailing data from its single-scan JPEGs in memory. Other JPEG encodings
and images needing rotation go through the renderer. S3 deployments can
keep a local copy for small sizes and an evictable copy of larger images.
This also applies to downloads and existing display uploads.
Original-mode sources always go through the renderer.
The root `cache_formats` list permits `"jpeg"`, `"webp"`, or both exactly once.
The default is `["jpeg"]`.
The browser's Accept header determines the preferred enabled format. List
order breaks ties and supplies the default when Accept is absent. An explicit
`fmt` overrides Accept. Unknown formats return 400, disabled formats or no
acceptable format return 406. Switching formats keeps existing cache entries.
Accept and Cookie are included in cache variation. Downloads always use
a processed display copy.

Supported images include static JPEG, PNG, WebP and single-page TIFF up to 128 MiB per
upload and Pillow's 60-million-pixel decode limit. Corrupt, animated, and
unsupported inputs are rejected. Non-media files are ignored with warnings.
RAW, HEIC and AVIF output are unsupported. Server-side Pillow processing runs in
the request thread.

Album and search pages render an initial batch of up to 48 photos and videos. A direct
photo link starts with the batch containing that photo. As either end of the
grid approaches the viewport, the browser requests the adjacent batch from
the same route with `?page=N&tiles=1`, preserving filters and language.
The lightbox shares these requests. Each request checks access and returns
tile HTML and photo data without rebuilding menus or album cards. The browser
offers a reload if the library revision or result count changes between
batches. Ordinary page links work without JavaScript.

Collection listings, tag albums and expanded home sections use the same
viewport observer and `tiles=1` requests, with 24 cards per batch. A folder
can return both subfolders and albums in one response. Each group goes
into its own grid with a full count. Opening a card records its batch on
the current history entry so Back can restore it without fetching all
preceding cards. SQL indexes and FTS avoid loading the whole media library
to render a page.

Album links from tag and search results carry `tag` and/or `q`. The home
preview uses `via=home` and the expanded recent list uses `via=recent`.
These parameters select the order for previous and next links. They never
filter the photos inside an album. A direct album link or a stale filter
falls back to accessible siblings. The server derives the return URL and
batch from the current album's position in the authorized list.

Each server process caches up to 16 lists of album paths and titles, keyed
by revision, query, active key names and filters. Gallery pages keep their
`private, no-store` policy. The browser remembers the last photo filename
and revision for each visited album in tab session storage. Forgetting
sharing keys clears those positions in that tab.

The tab also remembers whether select mode is on. The cursor focuses an
ordinary link and uses the rendered rows to find its neighbors, skipping
hidden preview cards. It shares the viewport's batch requests so a row can
continue across a batch boundary. If session storage is unavailable, the
cursor works on the current page and new pages open in normal mode.

Sync still serializes a full metadata snapshot and rebuilds effective metadata
in O(N), with a 128 MiB HTTP request limit. A streaming/delta protocol, job queue,
and load tests should precede claims about 100,000-photo deployments.

S3 deployments use [server-side placement settings](deployment.md#choosing-the-storage-split).
Source objects always go to the bucket. Each variant's effective pixel
bound determines its store. Large rendered images share a byte-limited
local LRU across requests and restarts. This cache has its own SQLite
file and never participates in source inventory checks. The viewer checks
access before reading either store or the LRU.

S3 uses standard AWS SDK credentials and private buckets. Objects are proxied
through LBX so checks cannot be bypassed with public object URLs. The S3 adapter
has contract tests that use a simulated SDK client. Backend migration consists of copying the same object keys and
changing deployment environment. No absolute storage URIs are stored in SQLite.

Pause sync for `lbx backup` plus object copying. The SQLite backup API handles
the database consistently even in WAL mode. Derived variants can be omitted
and regenerated. Never copy a live WAL database's main file alone. Both
backends retain uploads after a photo or album leaves the gallery.

`lbx audit --data DIR` compares object names and sizes with a published
SQLite snapshot. With S3, it lists the library's sources and variants,
scans local variants and reads the LRU index without touching recency.
The same size, placement, format and display JPEG rules as the renderer
determine which copies to keep. A purge reserves the SQLite writer while
checking references and removing files. Uploads write objects under the
same lock. S3 deletions are confined to generated variants. Only filesystem
deployments support `--purge --include-sources` to remove registered uploads
without live or trash references and their display mappings. An older
database backup can depend on those files, so keep its object backup too.
File deletion cannot be rolled back. After interruption, run the audit
again to finish cleanup.

Deferred features also include view statistics, automatic pruning, browser
administration, background jobs, and rate limiting (terminate/limit requests at
the reverse proxy if needed). SQLite schema migrations must be introduced before
upgrading existing installations across future incompatible schema changes.

## Video delivery

The root, a collection or a leaf album can set `video` independently of
media selection and access. Each field inherits separately. The default
`video.upload_mode` is `display`. Use `original` to add a backup. Only
albums whose `sync` includes `videos` contribute clips.
See [video settings and examples](../README.md#publish-videos).

The master sends the site default and the effective video settings of
albums that differ from it. The server validates every clip against its
album. Sync requires the server to acknowledge support for overrides
before sending files. A clip shared by multiple albums gets one playback
per distinct encoding and at most one original backup. An album references
the backup only when its effective video mode is `original`.

The master probes the first video stream excluding cover art and the first
audio stream. It caches duration, capture time, dimensions and codec details
with the source hash. The album's sort order controls date fallbacks.
Clip titles and captions use filename stems unless overridden.

Negotiation computes a playback key from the original hash, encoder settings
and pipeline version. A separate poster key depends on the original hash,
resolution, frame time and version. `video_assets` maps those keys to stored
hashes. Changing a poster or adding an original backup reuses the playback
copy. The master checks the input hash before preparing missing assets.
FFmpeg applies rotation, fits the display aspect ratio using square pixels,
drops metadata and chapters, and places the MP4 index before the media.
The master probes each conversion before upload and retains finished MP4s in
`.lbx/video-cache/` until acknowledged. A single network worker sends one
clip's outputs while the next clip converts.

Posters use the image upload endpoint with a `poster` key. Movies use
sequential 8 MiB chunks keyed by the SHA-256 of the actual bytes. The size
is the full object length. A playback upload carries its conversion key.
A backup upload carries only the size and offset. The server locks each
`uploads/<hash>.part` during appends and checks the offset. Once complete it
checks the digest and the top-level layout of playback MP4s, then stores
the object. The server trusts the authenticated master to validate codecs.
A retry asks for the staged offset and continues there.

Publication requires every referenced hash to be present. For a video,
`media.source_hash` points to the JPEG poster. The related `videos` row
links to playback and optional original hashes, duration and capture time.
The same album rules govern search, posters, cards, downloads and playback.
`/_/video/<album>/<filename>` resolves only the playback object and checks
access on every GET or HEAD. It supports a single byte range per request.
The server forwards the exact range to S3 or seeks on disk and delivers
blocks of at most 256 KiB. Backups have no viewer route.

## Video planning

Before any manifest sets `sync`, `estimate --video` and `benchmark --video`
inspect all leaf albums using the display defaults. Once configured, both
commands use the same selection as sync, including private and hidden
albums. The scanner applies album filters and ignores hidden files. With
video publishing enabled, clips at the root or beside subdirectories
block sync under the same hierarchy rule as photos.

Only same-size candidates need hashing to identify duplicates. LBX runs
`ffprobe` once per distinct source, skipping attached cover art and using
the first video and audio streams. The displayed dimensions account for
quarter-turn rotation. Duration comes from the video stream or, if
unavailable, the container. An unreadable file still contributes to source
bytes. The commands report all probe failures, label partial projections
and return a nonzero status. A failed software encode stops the trial.

LBX groups identical originals and counts each requested playback variant
once. It orders the variants by encoding options, source pixel count and
source bytes per second. It divides this list into equal-count groups and picks
the clip containing the midpoint of each group's total running time. Each
sample covers the middle ten seconds or the whole clip if shorter. The
projection multiplies each measured output byte rate by the corresponding
group duration and sums the results. Conversion time uses the same weights.
Short clips, scene changes and encoder startup costs can affect the result.

Each sync stages one video file at a time on the server. LBX estimates
the largest MP4 in each group by multiplying the sample's byte rate by
the longest clip duration in that group. It reserves temporary disk space
for the largest upload across these MP4s and any selected original backups.
As in the photo report, suggested capacity includes stored bytes and
temporary space plus a 20% margin on their sum. A source shared across
albums contributes one original backup if any of those albums requests it.
JPEG previews and their cached variants are outside the estimate.

FFmpeg produces one temporary MP4 at a time. By default the frame fits within
1920×1080 or 1080×1920 without upscaling and caps the rate at 30 fps.
The baseline uses libx264 at CRF 22 with the medium preset. On macOS the
benchmark repeats the sample with H.264 VideoToolbox at a 5 Mbps target
with software fallback disabled. The two settings do not guarantee equal
visual quality. Both encode audio as stereo AAC at 128 kbps if present.
Timing includes process startup and file I/O. Probing and output checks
are outside the timed interval. No server, upload or persistent conversion
cache is involved.
