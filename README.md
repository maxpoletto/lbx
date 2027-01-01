# LBX

LBX turns your photo directories into a self-hosted gallery with stable
paths, private sharing, full-text search and a keyboard/touch lightbox.
[Optional videos](#publish-videos) appear alongside photographs in the same albums.

It uses Flask, SQLite, and Pillow, with plain HTML, CSS, and
JavaScript. There is no frontend build, external font, database service, or
runtime image service.

## Try it

With [uv](https://docs.astral.sh/uv/getting-started/installation/) installed on
the machine where you will run LBX:

```sh
./dev lbx demo
```

The launcher installs locked dependencies and selects Python 3.11+ for that
host. It keeps a separate environment per checkout and platform in the host's
cache directory (`~/Library/Caches/lbx/venvs/` on macOS, `~/.cache/lbx/venvs/`
on Linux; `XDG_CACHE_HOME` is honored). This lets a Mac and a Linux VM share
the source tree without sharing interpreters, generated script paths, or native
packages. Use `./dev` for the commands below; bare `uv run` or `uv sync` would
default to creating a `.venv` inside the shared checkout again.

Alternatively, with an installed Python 3.11+, create an environment outside
the shared source tree on each host:

```sh
python3 -m venv "$HOME/.cache/lbx/manual-venv"
. "$HOME/.cache/lbx/manual-venv/bin/activate"
python -m pip install -e '.[dev]'
python -m lbx demo
```

With that manual environment active, use `lbx` in place of `./dev lbx` below.
Run `./dev lbx help` (or `-h`) for commands grouped by task and
`./dev lbx help sync` for help with a specific command. Help also works
after a library name, as in `./dev lbx my-photos help access grant`,
even when the drive is unplugged.

Open **http://127.0.0.1:8001**. To test on another port, run
`./dev lbx demo --port 9000`. Demo invitation links use the chosen port.
The demo is bundled and works offline after
installation. It creates `.demo/library` (including a private `.lbx`
directory) and `.demo/server`. Subsequent runs reuse them. Photo credits
appear in the captions and [demo credits](lbx/demo_assets/README.md).

Explore the private demo collection with an invitation:

```sh
./dev lbx --root .demo/library access share keepsakes --key family
```

Press **?** for [keyboard shortcuts](#keyboard-navigation). Use the arrow
keys or swipe to move between photographs. Photographs also have ordinary
links that work without JavaScript.

## Use your own photographs

```sh
./dev lbx init ./photos --name 'Our photographs' --author 'Your name'
mkdir -p photos/trips/norway
```

The root `manifest.json` gets a nonsecret `site_id`. If the manifest already
exists, `init` validates it and adds that field, preserving your other
settings. `--name` and `--author` apply when creating a new manifest.
LBX also creates a hidden `.lbx` directory inside the master. **Include it
in private backups.** It contains the keys that control your gallery.

Copy JPEG, PNG, WebP, or TIFF photographs into `photos/trips/norway/`. That's
enough to create an album titled `norway`. LBX uses an embedded caption or
description such as IPTC `Caption-Abstract` when available, then an embedded
title. If neither exists, the caption defaults to the filename without the
final extension (`DSC_0001.JPG` becomes `DSC_0001`). The photo title still
defaults to `DSC_0001`. The lightbox skips filename-only titles and captions.
Open **Details** to see the filename. Downloads use that filename's stem
and the extension of the delivered JPEG or WebP. Names keep their original case, spaces,
underscores, and punctuation.
Albums add no tags or description by default; tags and other inherited settings
from parent manifests still apply.

Only the root `manifest.json` is required. **Albums start hidden.**
Run `./dev lbx --root ./photos access show trips/norway --apply`
to show that album. Omit the path and `--apply` for the tree picker.
Set `"default_hidden": false` in the root manifest to show albums without
a local override. Private access rules still apply.

`"hidden": true` hides a directory and its descendants from visitors.
Hidden albums still upload. To skip uploads, choose which files to
[sync](#choose-what-to-sync) in the album editor. Review the result
locally with `lbx tree --summary` and against the server with
`lbx sync --dry-run`.

### Name a library

Optionally give a master a short name on each computer where you use it.

```sh
lbx library add my-photos --root /Volumes/Photos/exports
lbx library list
lbx my-photos tree --summary
lbx my-photos album 2026/hausstock
lbx my-photos sync --dry-run
```

For a new master use `lbx init DIR --library my-photos --server URL`.
A local name is independent of the title shown to visitors. You can also
select a master with `lbx --root DIR tree`, use `lbx tree DIR`, or run
`lbx tree` anywhere inside the master. Album paths after a library name
or `--root` are relative to that master.

The master is self-contained. When you move a drive to a new computer,
you can immediately use the library by path. Run `library add` to give
it a local name. This leaves the keys and server unchanged.

- **`.lbx/config.json`** inside the master holds its identity secret, owner
  API key, sharing keys and server URL. LBX creates the directory with mode
  `0700` and writes the file with mode `0600`. Keep the file private.
- **`.lbx/hash-cache.json`** is disposable. LBX rebuilds it from the media.
- **`.lbx/video-cache/`** holds completed MP4s awaiting upload confirmation.
  It can be discarded while sync is stopped.
- **`~/.config/lbx/libraries/<site_id>/config.json`** contains only a local
  name and master path. `$XDG_CONFIG_HOME` overrides `~/.config`. LBX checks
  the public ID against the mounted master to catch a different drive at
  the same path. Unnamed masters need no registration.

After moving a named master, run `lbx library set my-photos --root NEW_DIR`.
Use `lbx library rename my-photos trips` or `lbx library forget trips` to
change or remove a name, even with the drive unplugged. `library list`
shows the server URL when the master is available.

`lbx library set my-photos --server URL` changes the destination in the
master, so it applies on every computer using that drive. The same applies
when supplying `--server` to `library add`.

### Move a home profile into the master

If your keys are still in `~/.config/lbx`, plug in the drive on that
computer and pause edits and syncs. Preview the move, then back up the
listed private profile before using `--apply`.

```sh
./dev lbx library migrate /Volumes/Photos/exports
./dev lbx library migrate /Volumes/Photos/exports --apply
./dev lbx tree /Volumes/Photos/exports --summary
```

LBX verifies the profile on the drive before removing the home copy of the
keys. It moves a readable cache and retains any local name and path. The
move leaves manifests, photo URLs, invitations and the server unchanged.
If interrupted, repeat the command. Conflicting files stop the move.

### Edit the library, a collection or an album

Point the interactive editor at the library root to review its settings.

```sh
./dev lbx album ./photos
```

The root prompts cover the library name, home page heading, author, website
URL, description, tags, sorting, [featured tags](#gallery-navigation), image
limits, [video settings](#publish-videos) and [album layout](#album-layout).
You can also change filename filters, choose which media to sync, set
the default for hiding new albums and make the entire library private.
Only the root manifest changes. Albums keep their local overrides.

Use the same editor for a collection or an album.

```sh
./dev lbx album ./photos/trips
./dev lbx album ./photos/trips/norway
```

Both offer title, description, tags, sort order, media selection and
access. Albums also offer highlight and title photos. Selecting videos
adds encoding and backup prompts. Use `album --video DIRECTORY` to edit
just those settings without changing which files sync.

You can show an album and set it to private in the same edit. Review
who can see it after sync before saving. Hiding a parent hides every
descendant. Choosing public for an album keeps any private requirements
on its parents.

For private access, enter one key name per line. Any one of these keys
unlocks that level. Press **Tab** for active keys from the private profile.
See [Private sharing](#private-sharing).

In the editor, **Enter** keeps the current setting. Type `-` to reset it.
For existing translations, it prompts once per language.

- At the tag prompt, type a new tag or press **Tab** to browse tags used
  anywhere in the library, including on individual photos. Type a prefix to
  narrow the menu. **Tab** and **Shift+Tab** cycle through matches. Enter one
  tag per line, including spaces, then press **Enter** on a blank line to finish.
- Type `-summer` to remove `summer` from this album or `-` to clear its local
  tags. Inherited tags stay on the parent. Prefix a literal tag starting
  with `-`, `+` or `?` with `+`.
- [Sort order](#album-sort-order) and both photo prompts support completion. Type `?` to list
  choices. Only included filenames appear.

Review the changes and type `y` to save. **Ctrl+C** cancels. Keeping all defaults
leaves a new album without a manifest. Editing reads local metadata and leaves
the photos untouched. Run `sync` when ready to publish.

You can also edit `photos/trips/norway/manifest.json` directly. For example,
this manifest adds an alias and a translated caption.

```json
{
  "title": "Norway",
  "description": "Photos from a summer trip.",
  "tags": ["travel", "summer"],
  "aliases": ["norway"],
  "highlight_photo": "fjord.jpg",
  "title_photo": "ridge.jpg",
  "media": {
    "fjord.jpg": {
      "title": "Fjord",
      "caption": {"en": "Above the fjord", "it": "Sopra il fiordo"}
    }
  }
}
```

Use filenames from the album after applying filters. Both photos stay in
the grid. You can use the same file for both, or omit either field or set
it to `null` for its default.

- `highlight_photo` represents the album in collections, recent albums and
  search results. It defaults to the lexicographically first filename,
  independently of the album's sort order.
- `title_photo` adds a centered, cropped banner across the full window,
  500 pixels high. By default there is no banner.

**Upgrading an older library** — Older versions used `title_photo` for the
album card. To keep that look, rename it to `highlight_photo` before the
next sync. If you already set both, they now apply independently. Restart
the updated server before syncing.

All fields in album manifests are optional, so a file containing only `tags`
or `media` is valid. A manifest caption always wins, including a translation
or an explicit `"caption": ""` to suppress embedded text. Only the resulting
caption appears in the lightbox and contributes to caption search.

A directory holds subdirectories or selected media files, never both. An optional
local `readme.md` supplies the description
when the manifest omits it or sets it to empty text, including when there is no
album manifest.

### Album sort order

Try **Smart date** in an album’s **Sort by** menu or append `?sort=smart`
to the album URL. To make it the default, choose `smart` in `lbx album`
or add this field to a root, collection or album manifest and sync.
The closest setting wins.

```json
{
  "sort_order": "smart"
}
```

| `sort_order` | How LBX orders photos and videos |
| --- | --- |
| `taken` (default) | Use the photo’s EXIF date or the video’s creation time, then file modification time if missing. |
| `smart` | Use the same embedded date first, then a timestamp in the filename, then file modification time. |
| `name` | Sort by filename, ignoring case for ASCII letters. |
| `mtime` | Use the file’s modification time on the master. |

Dates run oldest first. Append `:rev` to any order to reverse it, for
example `smart:rev` for newest first. Filenames break ties in the same
direction.

For example, a video named `VID_20220408_223001.mp4` without a creation
time sorts at 22:30:01 on April 8, 2022. Smart date also recognizes names
like `PXL_20240229_000009123.TS.mp4`, `20220101T010203.jpg` and
`video-2009-11-07-16-22-40.mov`. It looks for a valid date and time
down to the second. It skips date-only names and ignores extra millisecond
digits. The inferred time affects ordering only. It never changes the
file or the date shown in Details.

### Keyboard navigation

In **normal mode**, use **←** and **→** to move at the current level, **Enter**
to go deeper and **Esc** to go back up. Open `2025/`, press **→** to move
to `2026/`, then **Enter** to open the first album. Arrow through albums
until you find one you like. Press **Enter** again to browse its photos.
**Esc** returns to that album so you can arrow to the next one.

| Where you are | ← / → | Enter | Esc |
| --- | --- | --- | --- |
| Collection | Sibling collection | First album, or a subcollection | Parent collection or home |
| Featured tag | Adjacent tag in menu order | Open the first result | Tags or home |
| Album | Adjacent album in the list | First or last viewed photo | Return to the list |
| Viewer | Previous or next item | Activate the focused control | Return to the grid |

In the video viewer, **Space** plays or pauses the clip. If the player
itself has focus, the browser handles its own controls, including seeking.
Use the arrows beside the player to change items at any time.

The arrows beside a title follow the same order. Navigation stops at each
end and skips anything you can't view. Open an album from **#bike** to step
through matching albums, even across different years. Each album opens in
full. Recent albums keep their recency order. A direct album link follows
the directory order within its collection.

**Enter** activates a focused card or control. The tab remembers the last
photo viewed in each album until the library revision changes or you forget
sharing keys. **↑** and **↓** scroll the page. Press **/** to search or
**?** to see the shortcuts. **Esc** dismisses an open menu or dialog first.

Press **Space** on a grid to switch to **select mode**. A green outline
appears on the top-left thumbnail. Use all four arrows to move it and
**Enter** to open the selection. Left and right stop at the edges of a row.
Up and down follow the nearest column, even across sections.

In the photo viewer, **←** and **→** still step through photos. **Esc**
returns to the last photo you viewed in the grid. To change albums,
press **Esc** again, move to another album in the collection or tag
results and press **Enter**. Select mode stays on in this tab until you
press **Space** again on a grid.

### Gallery navigation

The home page previews up to two rows each of top-level collections, tags
and recent albums. **More** opens the full list. Recent albums are ordered
by the most recently modified photo in each album.
Collection, tag and album covers use a 16:10 crop and stay within 540 pixels
even on a short row. An incomplete final row keeps the same column widths
as the rows above.

Collections, tag results and the full lists behind **More** load 24 cards
at a time as you scroll. Open an album and use **Back** to return to its
card. With JavaScript off, use **Previous** and **Next** to change pages.
The Collections and Tags menus are available throughout the gallery.

Visitors see a collection only when they can open at least one album
somewhere inside it. For example, if every album under `2002/` is hidden,
the year disappears from the gallery. If the albums are private, opening
a valid sharing link can bring the year back into view.

To choose the tags shown on the home page and in the Tags menu, run
`./dev lbx album ./photos` and choose **pick** at the featured tags prompt.
You can also add a list to the root `manifest.json` and sync.

```json
{
  "featured_tags": ["travel", "summer", "mountains"]
}
```

The list sets the display order. Only tags on photos the visitor can see
appear. Omit `featured_tags` for all visible tags in alphabetical order or
use `[]` to hide the Tags menu and home section. The ordinary `tags` field
still assigns tags to photos. Every visible tag remains searchable.

Press **/** or click the search field to find collections and tags as you
type. Suggestions include nested collections and unfeatured tags. Use
**↑** or **↓** and **Enter** to open a suggestion, or **Esc** to dismiss
the list. Press **Enter** without selecting a suggestion to search photos
and albums for the words you typed.

Select a tag or enter its exact name with a leading `#`, such as `#bike`.
Tag results open on **Albums** by default. An album appears once if any of
its photos match, including tags inherited from folders. A count like
**3 of 40** means three photos match. Open the card to see all 40.
Switch to **Photographs** to browse just the matches across albums.
The browser remembers your last choice for other tags. Copy the results
URL to share that view with someone who has access.

### Album layout

Album photos run left to right, then top to bottom, in the same order as the
lightbox. Photo grids in albums and search results load 48 photos at a time as
you scroll. You can keep using the arrow keys or swiping through the whole
set. A direct link opens at that photo, and closing the lightbox brings its
thumbnail into view. With JavaScript off, use **Previous** and **Next**.

To show square thumbnails with captions and no numbers throughout the
library, add these fields to the existing root `manifest.json`.

```json
{
  "thumbnail_shape": "square",
  "thumbnail_size": 320,
  "show_captions": true,
  "show_photo_numbers": false
}
```

Each setting inherits independently. For example, a folder or album with
`{"show_captions": false}` under that root gets a grid of squares with no
labels. The defaults are `"original"` proportions and both labels visible.
Search and tag photo grids use the root settings so photos from different
albums share one layout. When enabled, labels show the caption and the
photo's position in the results. Album overrides apply inside that album.

`thumbnail_size` sets the maximum displayed width in CSS pixels (64–1600,
default 320). LBX fits equal columns across the page, with at least two on
phones. The compact view adds one column. Changing this setting leaves the
image files and download resolution alone.

Square thumbnails show a centered crop. Captions fit on one line with an
ellipsis when needed. The lightbox keeps the full image, caption and counter
regardless of grid settings. Restart the server after upgrading LBX, then run
a normal `sync` to publish manifest changes.

### Embed a photograph

Prefix a photo's canonical path with `/_/raw` to get the image on its own.
For example, `/trips/norway/fjord.jpg` opens the viewer, and this HTML
displays the same photograph in another page.

```html
<img src="https://photos.example.org/_/raw/trips/norway/fjord.jpg?size=small"
     alt="A morning on the fjord">
```

Use a [named image size](#uploads-and-display-limits) for the longest
edge. The default is `large`. The library's size limit and configured
formats still apply. LBX serves a display image and checks access to that
exact album and filename. Replacing the file at the same path updates the
embed on sync. Moving or renaming it requires updating the link.

For a public website, use a public, visible album. Private images need a
visitor's authorized session cookie. Keep sharing keys out of embed URLs.

### Choose what to upload

LBX keeps your local files untouched. By default, `"upload_mode": "original"`
sends a full copy of each unique file to the server. The `max_size` limit then
applies only to photos sent to viewers, including downloads.

For a smaller gallery server, choose **display** in `./dev lbx album ./photos`
or set these fields in the existing root `manifest.json`.

```json
{
  "upload_mode": "display",
  "max_size": 2400
}
```

The client sends a JPEG with a longest edge of at most 2400 pixels. Smaller
photos are re-encoded at their current dimensions. The server uses the JPEG
as the source for thumbnails, the lightbox and downloads. That adds a lossy
JPEG encoding step. Captions, dates and camera settings still work. **Keep
a separate backup of your originals.**

Display mode requires a positive `max_size`. Raising the limit lets the next
sync create larger copies from your local files. Changing the mode or size
can require a whole new set of uploads. The server keeps replaced sources in
[trash](#review-removals). Use [the storage audit](#audit-server-storage)
to review disk and S3 usage and clean up obsolete cached images.
Restart the server with the updated code before your first display sync.

LBX converts missing display JPEGs in parallel on the master machine. The
default is one worker per available CPU, up to four. Each worker can use
hundreds of MiB for large photos. Set `sync --jobs 1` to run serially or
`sync -j 6` to try six workers. The same setting applies to `sync --dry-run`.
Original uploads skip conversion. Both modes send one file at a time.

To choose a worker count on your own machine, run a read-only trial against
your initialized library.

```sh
./dev lbx benchmark ./photos --sample 24 --jobs 1 2 4 6 8
```

LBX times a read and hash pass, then converts the same sample at each worker
count. It uses the root `max_size` or 2400 if uncapped. The table reports
photos per second, average CPU cores in use, and speedup over one worker.
The suggestion picks the smallest pool within 5% of peak throughput. Use
that count with `sync --jobs N` to try it. The benchmark never contacts a
server, updates the hash cache, or saves the converted JPEGs. Reads can hit
the OS cache and sync speed also depends on the network and server.

### Choose a viewer format

LBX caches **JPEG only** by default. JPEG is quick to encode when a photo
is first viewed. To use WebP alone or let browsers choose, run
`./dev lbx album ./photos` and select `webp` or `both` at the viewer cache
prompt. You can also set `cache_formats` in the root `manifest.json`.

| Setting | Images served and cached |
| --- | --- |
| `["jpeg"]` or omitted | JPEG |
| `["webp"]` | WebP |
| `["jpeg", "webp"]` | The browser's preferred format, with JPEG first on a tie |

Sync to publish the change. It requires no new uploads. The server keeps old
cached files. Display uploads always use JPEG, regardless of the viewer
format. If existing links explicitly use `?fmt=webp`, enable WebP to keep
them working after upgrading the server.

### Estimate server storage

Before provisioning a server, run this on the computer with your initialized
photo library. It works offline and leaves the library and hash cache unchanged.

```sh
./dev lbx estimate ./photos
```

Both estimates start with the same counts and sizes as
[`tree --summary`](#inspect-the-hierarchy), before deduplication. The
next section counts the albums that contain at least one included file of
the requested type. A photo in two albums counts toward both albums and
uses space for one original.

The default estimate covers **unique photo originals**. Use
`./dev lbx estimate ./photos --video` to [plan video storage](#plan-video-storage)
separately. Only the upload and cache estimates use samples. LBX measures
the full size of the selected originals even with `--sample 0`.

- **First sync to an empty server** counts each distinct photo once.
  In display mode LBX estimates the size of the JPEG uploads by sampling.
  It includes allowances for SQLite and a temporary upload. LBX applies
  the same filters as sync, hashes only files of identical size and
  reuses valid cached hashes.
- **On-demand cache** estimates what happens if viewers eventually request
  every available size. LBX samples up to 16 originals across the file-size
  range and measures only the configured formats using your `max_size`.
  In display mode, a JPEG that already fits the requested size serves
  directly from the upload with metadata removed. For a 2400 px upload,
  only the 480, 800 and 1600 px JPEGs need extra storage.
  The suggested capacity includes the full cache and 20% extra space. Actual
  usage depends on the images and which sizes people request. Existing
  cache entries from older versions remain on disk.

Use `--sample 64` for a larger sample. `--sample 0` skips image encoding.
In display mode that leaves only local original sizes to report. Budget
separately for backups and growth.

For a [split deployment](docs/deployment.md#choosing-the-storage-split),
compare layouts offline. No bucket or credentials are required.

```sh
./dev lbx estimate ./photos --s3
./dev lbx estimate ./photos --s3-min-size 1500 --sample 0
./dev lbx estimate ./photos --s3 --video
./dev lbx estimate ./photos --s3-min-size 2400 --s3-cache-mib 4096
./dev lbx estimate ./photos --s3-min-size sources
```

Use `--sample 0` to see which sizes go where without encoding photos.
The sampled report gives separate S3 and server disk totals, including the local
copies of display JPEGs, a bounded disk cache for S3 images, and temporary
upload space on the server. Both capacity figures include 20% headroom.
Use the same cutoff and cache budget as the server. These options only
affect the estimate. Without S3, the entire estimate is for local disk.

For an **existing server**, use `./dev lbx sync ./photos --dry-run` to see
the extra bytes needed for this upload. In display mode this encodes every
missing JPEG locally to measure it, so it can take longer than `estimate`.

### Plan video storage

Use `--video` for a separate, local report before or after enabling video
sync. If no manifest contains `sync`, the header shows zero videos selected
for sync and the video section previews clips from all leaf albums. Once
any manifest sets `sync`, the report covers only clips selected for sync.
This lets you measure a single test album. These commands leave the master,
its cache and the server untouched.

Install [FFmpeg](https://ffmpeg.org/download.html) on the master machine
for these commands. On macOS, [Homebrew's FFmpeg package](https://formulae.brew.sh/formula/ffmpeg)
includes both `ffprobe` and `ffmpeg` with the libx264 encoder.

```sh
brew install ffmpeg
```

First, check what you have. This reads metadata with `ffprobe` and reports
counts, storage and total duration without converting anything. It lists
video and audio codecs and the eight most common resolutions, counting
each readable original once. Add `-v` for file types, the largest file
size, frame rates and a line for each distinct video.

```sh
./dev lbx estimate ./photos --video --sample 0
```

Then measure playback copies. Choose either command. The benchmark includes
the estimate and also tries Apple's VideoToolbox encoder on macOS.

```sh
./dev lbx estimate ./photos --video
./dev lbx benchmark ./photos --video --sample 16
```

- **Unique video originals** gives the exact local size after deduplication.
  The scanner includes hidden and private albums and applies inherited
  filename filters. It checks MP4, MOV, AVI, MPG, MPEG, M4V, MTS, M2TS, MKV
  and WebM files in leaf albums.
- **Estimated playback MP4s** projects storage for the web copies. A clip
  in two albums shares one MP4 if both use the same playback settings.
  LBX counts one backup if any album containing that clip sets or
  inherits `"upload_mode": "original"` inside `video`.
  When an album or collection overrides the library's backup setting,
  the report shows how many unique originals are affected and their size.
  Use `estimate --video --sample 0 -v` to list affected albums without
  encoding clips.
- **Temporary upload space** is the local disk space the server needs for
  its largest upload. LBX stages one complete file at a time, even with S3.
  It compares the largest estimated MP4 with the largest original selected
  for backup and uses the larger size.
- **Suggested capacity** adds 20% to the combined size of the playback MP4s,
  selected backups and temporary upload space. The estimate excludes
  JPEG previews and their cached sizes. A preview, also called a *poster*,
  is the still frame shown in the album and in the player before playback.
- **Conversion time** estimates how long it would take to encode all
  selected videos one at a time. `estimate --video -v` and `benchmark --video`
  also show how fast the sample encoded. A speed of 2× means a minute of
  footage took about 30 seconds to convert. VideoToolbox and libx264 use
  different quality settings, so compare both speed and size.

The estimate samples 16 videos by default and the benchmark samples 24.
LBX converts up to ten seconds from the middle of each clip and deletes
the temporary MP4 after measuring it. A larger sample helps with varied
footage. If probing fails, the report identifies the files and marks the
results as partial. See [how video estimates work](docs/design.md#video-planning).

### Choose what to sync

Run `./dev lbx album ./photos/trips` and choose a value at **Synchronize**.
The same choices work at the root, in a collection or in an album.

| Editor choice | Manifest field | Effect |
| --- | --- | --- |
| **inherit** | Omit `sync` | Use the nearest parent's choice. The root defaults to photos. |
| **photos** | `"sync": ["photos"]` | Include only photographs. |
| **videos** | `"sync": ["videos"]` | Include only videos. |
| **both** | `"sync": ["photos", "videos"]` | Include both kinds of media. |
| **none** | `"sync": []` | Exclude this directory and its entire subtree. |

A nonempty list replaces the inherited list. For example, select **both**
at the root, **photos** in `trips` and **both** in `trips/norway` to make
Norway the only trip with videos. **None** stops traversal. LBX skips all
child manifests and media under that directory, even if a child selects
**both**. The local tree marks the excluded directory and omits its contents.

Excluding published media requires [reviewing removals](#review-removals).
Local files, access rules and child manifests stay intact. To temporarily
hide an album while continuing to upload it, use `access hide`.

### Publish videos

Install FFmpeg on the master as described [above](#plan-video-storage).
Restart the updated server before syncing. It needs no video tools.

**To try one album**, leave the root manifest alone. Choose **both** in
that album's editor or add `"sync": ["photos", "videos"]` to its
`manifest.json`. Preview which clips will be public or private.
Sync still processes changes elsewhere in the library.

```sh
./dev lbx album ./photos/trips/norway
./dev lbx estimate ./photos --video --sample 0
./dev lbx sync ./photos --dry-run -v
```

Each field inside `video` inherits independently. Changing these options
alone leaves media selection unchanged. Type `-` to reset an individual
field to its inherited value. This example selects both kinds of media
and spells out the default video settings.

```json
{
  "sync": ["photos", "videos"],
  "video": {
    "upload_mode": "display",
    "max_resolution": 1080,
    "max_fps": 30,
    "encoder": "libx264",
    "quality": 22
  }
}
```

- **display** stores a JPEG preview and a browser-ready MP4 for each clip.
  **original** also stores the exact master file. Visitors can download the
  MP4 only. Keep a separate backup. The root photo `upload_mode` and
  `max_size` are independent of these video settings.
- **max_resolution** accepts 144–2160. At 1080, playback fits inside
  1920×1080 for landscape or 1080×1920 for portrait, without enlarging
  smaller files. **max_fps** accepts 1–60.
- **libx264** uses constant quality (CRF 1–51). Lower numbers usually
  produce larger files. For faster encoding on a compatible Mac, choose
  **h264_videotoolbox**. It targets 5 Mbps and ignores `quality`.
  Both produce H.264 with stereo AAC when audio is present.

**Review access before publishing.** Videos inherit the same access as
photos in their album, including albums already public on the server.
Hidden albums upload too. Use the verbose preview to check each album.

```sh
./dev lbx sync ./photos --dry-run -v
./dev lbx sync ./photos
```

Sync runs one video encoder at a time while uploading the previous clip.
Allow working space on the master for two clips' playback copies, including
any variants needed for different album settings. The server
stages one file at a time in 8 MiB chunks. After an interruption, rerun
`sync` to resume. A complete MP4 waiting on the master can be reused.
A clip interrupted mid-encode starts its conversion again. The existing
gallery stays in place until the whole sync succeeds.

A clip can supply an album card or banner. By default LBX picks the frame
10% into the clip. To select a different frame, set `poster_time` in
seconds in the album's `manifest.json`. Choose a time before the end.

```json
{
  "highlight_photo": "lake.MOV",
  "media": {
    "lake.MOV": {"caption": "A morning crossing", "poster_time": 3.5}
  }
}
```

The grid shows posters with a play symbol and duration. Open one to
play, seek or go fullscreen with the browser controls. The ordinary
album URL plus the original filename opens the viewer, even if the
original file was an AVI or MOV. Use `/_/video/trips/norway/lake.MOV`
for the playback MP4 and `/_/raw/trips/norway/lake.MOV` for the JPEG preview.
Both URLs require access to the album.

To stop syncing clips in a collection, choose **photos** there and
check for albums that explicitly select videos. LBX keeps captions
and artwork choices in the manifests and falls back to default artwork
when the selected file is excluded.

### Validate and sync

For an optional offline check of the entire archive, run

```sh
./dev lbx doctor ./photos
```

Validation visits the whole tree and reports discovered errors and warnings together, including
mixed directories found inside other mixed directories. A directory containing
both selected media and subdirectories blocks sync. Move loose files into
an album subdirectory or move the nested albums alongside their parent.
Warnings such as unsupported files allow sync to proceed. A
failed validation makes no server requests and leaves the published gallery
unchanged. Metadata and hierarchy checks finish before photo hashing begins.
Use `--verify-images` to also decode images and report corrupt sources together.

Start the server in one terminal:

```sh
./dev lbx --root ./photos serve --data ./data
```

`serve` prints the absolute server data directory at startup. Relative paths
are resolved from the directory where you run `dev`. For example, running
`./lbx/dev lbx --root ./photos serve --data ./data` from `~/src` uses
`~/src/data` and the profile for `~/src/photos`. A registered library can
use `./dev lbx my-photos serve --data ./data`.

The name and `--root` forms read the API key from the mounted master.
On a separate host, set `LBX_API_KEY` in the service environment to the
`api_key` from the master's `.lbx/config.json`. For a development server
run `lbx serve --data /srv/lbx/data` on that host. It needs neither the
master nor a local registration. For production, see
[Running the server](#running-the-server).

Choose a separate `--data` directory for SQLite and uploaded image copies.
The CLI rejects a server data directory inside an initialized master library.
Before the first successful sync, the homepage
shows "No library synced yet" rather than a missing-page error.
If you previously used the photo directory for `--data`, check for the generated
`lbx.sqlite3*` files and `objects/` directory there and move that server data out
of the master tree.

The server defaults to port **8001**. Pass `--port 9000` to choose another
port and point the CLI at it with `--server http://127.0.0.1:9000`.
The development server skips successful sync requests in its logs. Start
`serve` or `demo` with `-v` (`--verbose`) to see those requests too.

Keep that server running, then sync in another terminal:

```sh
./dev lbx sync ./photos --dry-run
./dev lbx sync ./photos
```

When using a master by path, set the server URL with `--server`, `LBX_SERVER`,
or the private profile's `server` field. Remote sync requires HTTPS. Loopback
HTTP works for development.

Sync scans the **whole library**, uses a local stat/hash cache, uploads only
missing content, and publishes metadata in one SQLite transaction. Editing an
image is detected even if its manifest stays unchanged. `--rehash` bypasses the
cache. A normal sync stops before uploading if anything would disappear.
Interrupted uploads can be retried. A failed commit leaves the previous
gallery visible.

`doctor` and `sync` both start with a recursive inventory and file-size check.
The terminal shows live file/byte totals while discovering the tree, then a
byte-weighted hashing bar with a phase-specific ETA. The upload bar counts
bytes for originals and files for display JPEGs. It shows files per second
for display uploads when space permits. Timings include server validation.
`--verify-images` also shows a verification bar. Cached files are excluded from the hashing
workload, and uploads count only missing unique sources. An upload advances only
after the server accepts the file. Progress goes to stderr. Use `--no-progress`
to disable it.

By default, `sync` reuses one terminal line and shows the current filename.
Redirecting stderr hides the live display. Use `sync -v` (`--verbose`) for
phase summaries, individual warnings, the change counts and each upload path.
Dry runs and verbose syncs show the server URL and revision, plus existing
albums that would become visible or hidden. A change to album visibility
can require **zero uploads**. Run `sync` to publish it even if the file
counts are unchanged. Deletion counts and blocking errors are always shown.
`doctor` lists all warnings and keeps phase summaries when redirected.

| Command | Local work | Server work |
| --- | --- | --- |
| `estimate` | Plan photo storage or use `--video` to inspect clips and estimate playback sizes. | None. |
| `benchmark` | Time local display JPEG conversion at several worker counts or use `--video` for MP4 trials. | None. |
| `tree` | Print the hierarchy and access rules or use `--summary` for totals by collection. Neither reads photo contents. | Read a published revision via `lbx --server URL tree` or `tree --data DIR`. |
| `doctor` | Validate the tree, rehash included files and probe selected videos. `--verify-images` also decodes each unique photo. Refreshes the local hash cache. | None. |
| `sync` | Validate the tree, hash changed files and prepare missing display JPEGs, video posters and MP4s. `--rehash` forces all hashes. | Negotiate missing sources, validate and store uploads, and publish metadata. |

To check why a collection is missing from the gallery, run
`./dev lbx tree ./photos --summary`. Compare the published version with
`./dev lbx tree --data ./data --summary` on the server. A full `doctor` run
includes the same table. Each cell counts albums and included items after filename filters,
including repeat copies. With video enabled the totals include clips. Rows use top-level directory
names. Albums directly under the library root share the `(root)` row.

```text
Visibility by collection (albums / photos)
Collection          Public         Private          Hidden
2002/                0 / 0           0 / 0          3 / 75
2003/               2 / 40          1 / 10           0 / 0
Total               2 / 40          1 / 10          3 / 75
Sync includes hidden albums. Visitors cannot see them.
Selected for sync · 125 photos (1.0 GiB) · 0 videos (0 B)
Total before deduplication · 1.0 GiB (1,073,741,824 bytes)
```

Both reports include inherited settings.
Public albums are open to everyone. Private albums require matching sharing
keys. A hidden album or ancestor takes precedence over both. Sync still
includes those files, but the gallery hides them even from key holders.

You can go straight to `sync`. A full `doctor` run reads every included file
even on a cache hit, checks readability and counts unique sources. A
subsequent `sync` can reuse those hashes.

For a library synced before embedded captions were supported, run a normal
`sync`. The one-time **Captions** phase reads missing metadata locally
while reusing cached hashes. Unchanged originals already on the server need
no upload. LBX caches the result even when a photo has no embedded caption.

`sync --dry-run` scans, hashes and negotiates with the server. It reports the
bytes to upload and the projected total for stored sources, including
uploads retained in trash. These figures exclude SQLite and
the image cache. When videos need uploading, the byte count covers photos
only and LBX omits the combined total. Use `estimate --video` for a separate
projection. Dry runs skip video conversion, uploads, publication and local
cache updates.

If a sync will hide previously visible albums, LBX warns with album
and photo counts. `sync --dry-run` lists their paths before publication,
including changes made by editing a manifest by hand. A regular sync
continues after the warning. Use `--verbose` to list paths during sync.

### Review removals

Removing, renaming or excluding a directory or file can remove paths
from the published gallery. Preview the whole sync, then confirm it.

```sh
./dev lbx sync ./photos --prune
./dev lbx sync ./photos --prune --apply
```

**`--prune` alone is a dry run.** Review the server URL and revision,
removed collections and albums, individual files leaving other albums
and estimated bytes moving to trash. Shared uploads still in use count
as zero bytes. The second command rescans the master and publishes all
changes, including additions. Run both against the same master and server.

Removing media frees no upload space. The server saves the old path,
filename, metadata and stored object hashes in SQLite trash. Replacing
an upload at the same path also saves the previous version, even on a
normal sync. This works for local and S3 storage. Trash has no expiry,
viewer access or restore command. Restore files on the master and sync
again to republish them. Back up SQLite alongside your objects.

### Uploads and display limits

Local and remote servers use the same HTTP protocol. Uploads are sequential.
For photos the server checks each file's hash, fully decodes it to detect
corruption, extracts image
metadata, and stores the **uploaded bytes unchanged**. Display mode resizes
photos locally in parallel while the previous upload completes.

Use `lbx help album` for the image sizes or `lbx album` at the master
root to edit the settings interactively. The two manifest fields accept
integer values throughout their ranges.

| Manifest field | Where | Valid values | Effect |
| --- | --- | --- | --- |
| `max_size` | Root only | 1–20,000 px. In `original` upload mode, 0 or omission removes the site cap. | Caps the longest edge of delivered images, including downloads, and of display uploads. `init` sets 2400. |
| `thumbnail_size` | Root, collection or album | 64–1600 CSS px, default 320 | Sets the maximum grid width per thumbnail. Changing it leaves the generated sizes alone. |

The `size` parameter in [image URLs](#embed-a-photograph) accepts one of
five names. Each bound is a maximum longest edge in pixels.

| Name | `thumb` | `small` | `medium` | `large` | `original` |
| --- | ---: | ---: | ---: | ---: | ---: |
| Uncapped | 480 | 800 | 1600 | 2400 | 20,000 |
| `"max_size": 2400` | 480 | 800 | 1600 | 2400 | 2400 |
| `"max_size": 1500` | 480 | 800 | 1500 | 1500 | 1500 |

Equal bounds share one variant per format. Even `size=original` serves a
processed image. LBX applies the [S3 cutoff](docs/deployment.md#choosing-the-storage-split)
to the capped bounds. Only the server configuration controls storage
placement and [prewarming](docs/deployment.md#enable-prewarming-or-change-the-cutoff).

### Inspect the hierarchy

Use `lbx --server photos.example.org tree` for the live published hierarchy,
or add `--summary` for totals. `lbx --server photos.example.org status`
shows the revision and last sync time. LBX reads the key from a single
mounted and registered master matching that URL. With the drive unplugged,
supply `LBX_API_KEY`. This is a full owner credential. Keep it private.

The global `--server` selector is read-only. Edit the master locally and
run `sync` to publish. `--data` points at local server storage and is
useful on the server itself.

A library name or path shows the **local master**, including unpublished
edits. A report headed `Server revision` shows the published settings.
If an album looks public locally but is missing from the site, compare
the two trees and use `sync --dry-run` to check the destination and pending
changes. Run the `--data` form on the host with the SQLite database.

```sh
./dev lbx tree ./photos
./dev lbx tree --data ./data
```

```text
Directory         Photos  Access
./                   127  Public
├── 2025/             12  Hidden
│   └── Winter        12  Hidden
└── 2026/            115  Private · (family OR friends)
    ├── Alps          45  Private · (family OR friends) AND hiking
    └── Coast         70  Private · (family OR friends)
Selected for sync · 127 photos (1.2 GiB) · 0 videos (0 B)
Total before deduplication · 1.2 GiB (1,288,490,188 bytes)
```

A trailing slash marks a folder. Its count includes selected photos and
videos throughout its subtree, including repeat copies and hidden albums.
Access includes all inherited restrictions. Expired and revoked keys are
marked next to their names. The report contains private names but no tokens
or invitation links.

Local `tree` and `tree --summary` keep the final inventory size. They sum
file lengths before deduplication, resizing or video conversion. This
includes files already on the server. Published trees omit local sizes.

**Comparing with `du -sh`** — `du` measures allocated disk space across
the entire directory. That includes dot directories such as `.lbx` and
`.picasaoriginals`, unsupported files, and anything skipped by `sync` or
filename filters. Filesystem allocation can also differ from file lengths.

## Private sharing

Run `lbx my-photos access` for a guided menu. Inside the master you can
simply use `lbx access`. Tab completes names and paths, and `?` lists
choices. Scripted commands work without a terminal.

### Inspect access

```sh
lbx my-photos access list
lbx my-photos access inspect family
lbx my-photos access inspect 2026/Alps
lbx my-photos access inspect --key family --key hiking
lbx --server photos.example.org access inspect family --json
```

A key report shows where the key is assigned, the private albums a new
visitor can open with it and the number of public albums. An album report
explains inherited rules and lists keys that work alone. In the tree above,
`family` opens Coast. Alps needs `hiking` as well. Use `--album` or `--key`
to disambiguate identical names. Add `--json` to either report or `list`.
For scripts, `access inspect family --paths` prints just the unlocked private albums.

### Create a key and print an invitation

```sh
lbx my-photos access create family --expires 90
lbx my-photos album trips/norway
lbx my-photos sync
lbx my-photos access share trips/norway --key family
```

Omit `--expires` for no expiry. In the album editor show the album, set
visibility to private and add the **key name** `family`. Its **token** stays in the
private profile. Only the name goes in manifests.

Run `access share` without a path to pick a folder, album or photo.
Repeat `--key` to satisfy every private level. LBX validates the destination
and active keys locally. Scripts receive the URL on stdout and scope
information on stderr. Use `--url https://photos.example.org` to override
the public address for this link. LBX never sends a message.

**Treat an invitation like a password.** The path chooses where a visitor
starts. The keys work everywhere they grant access. The browser remembers
keys across visits in a signed cookie. Private media, search results and
listings require permission on every request.

### Change several albums together

To make two albums available to family, grant the key and show both
albums. Review each batch by omitting `--apply`.

```sh
lbx my-photos access grant family 2026/hausstock 2026/rigi
lbx my-photos access grant family 2026/hausstock 2026/rigi --apply
lbx my-photos access show 2026/hausstock 2026/rigi --apply
lbx my-photos sync
```

To hide a whole collection temporarily, use its directory path.

```sh
lbx my-photos access hide 2026
lbx my-photos access hide 2026 --apply
lbx my-photos sync
```

The preview names the albums that will disappear and counts their photos.
LBX edits only `2026/manifest.json`. All keys and descendant settings stay
intact. Run `lbx my-photos access show 2026 --apply` and sync to restore
the collection. Individually hidden albums stay hidden. If a hidden
collection blocks an album, include both paths in the same `show` batch.

Run `lbx my-photos access show` for the tree picker. The same picker
works with `hide`, `grant outdoors` and `remove outdoors`.
Type `2026` and press **Space** on the year to select its eligible albums.
An album's current access appears next to its name. Checkboxes show pending
changes. A dash marks a partially selected folder. A dot means no matching
albums can change on that row. `[F]` marks an edit to the folder itself.

| Key | Action |
| --- | --- |
| ↑, ↓, Tab, Page Up, Page Down, Home, End | Move through the tree |
| Space | Toggle an album or the matching albums below a folder |
| Ctrl-F | Toggle the folder itself, including its effect on the entire subtree |
| Ctrl-A / Ctrl-N | Select matching albums / clear selections in view |
| Ctrl-U | Clear the filter, keeping selections |
| Enter / Ctrl-C | Review the changes / cancel |

Ctrl-U then Ctrl-N clears the whole selection. **Space** on a year edits
the selected albums individually. **Ctrl-F** edits the year’s own rule,
which also applies to future albums. To show individual albums below
a hidden folder, select the folder itself first.

An explicit path edits that album or collection's own manifest. Use `.`
for the root. The default is a preview. Add `--apply` to save locally.

**Granting a key to a public album makes it private.** The key becomes
its only local requirement. LBX creates an album manifest if needed and
preserves other metadata. For an existing private group, `grant` adds the
key as another alternative. A grant already covered by an ancestor does
nothing. A blocked grant identifies the ancestor that prevents access.
You can prepare keys while an album or collection is hidden. Granting
a key leaves it hidden.

Use `lbx my-photos access remove family 2026/rigi --apply` to undo a
grant without revoking the key. In the remove picker, Ctrl-A selects all
matching album assignments.
**Removing the last local key hides the album or collection.** The
preview lists newly hidden albums and counts their photos. Descendants
keep their settings. If you show that directory again, only inherited
requirements and any new grants apply there. Without either, it becomes
public. Revoking a key everywhere leaves the manifest entries in place.

LBX checks the whole batch before saving and replaces each manifest
atomically. If interrupted, review the reported paths and repeat the
command before syncing.

Use NUL-separated paths for a pipeline. This previews adding `friends`
to the private albums that `family` can open alone.

```sh
lbx my-photos access inspect family --print0 |
  lbx my-photos access grant friends --from0
```

Pass album paths relative to the master, absolute paths, or paths completed
from your working directory. `--from0` accepts the same forms from
`find -print0`. LBX resolves each argument to a single album under the
selected master. Equivalent Unicode spellings of accents match, and
repeated paths count once. Missing or ambiguous matches stop the batch.

### Revoke a key everywhere

`lbx my-photos access revoke family` previews the change and warns about
groups that would lose their last active key. Repeat with `--apply` to
save locally and run `lbx my-photos sync` to invalidate that key in links
and existing sessions. Saved copies of photos remain with recipients.

## Durability and deployment

Back up the **entire master**, including the hidden `.lbx/config.json`.
If your backup tool skips dotfiles, explicitly include this file. The
hash cache and local name mapping can be rebuilt. Anyone who can read
the profile can use the gallery's owner API key and invitation tokens.
Protect the drive and its backups, and exclude `.lbx` from copies for
other people.

To check a restore on another computer, run `lbx tree RESTORED_DIR --summary`.
Use `lbx library add my-photos --root RESTORED_DIR` to recreate the local
name. No initialization is needed. A fresh server can be rebuilt by syncing
this master. The identity secret keeps media URLs stable for identical
uploaded bytes. Re-encoding a display JPEG can change its media ID.

For a faster server restore, also keep a consistent **SQLite snapshot and
object store**. Pause sync, run `lbx backup --data ./data --output
/backup/lbx.sqlite3`, then copy `data/objects/` before resuming sync.
This preserves the server trash, including versions absent from the master.

### Audit server storage

Run these on the server, using the same data directory as `serve`. The first
command previews the cleanup. Add `-v` to list individual files.

```sh
./dev lbx audit --data ./data
./dev lbx audit --data ./data --purge
```

`--purge` alone clears obsolete cached images. That includes redundant
full-size display JPEGs, old sizes and formats, and thumbnails of photos
that have left the library. It keeps current cache entries and all uploads.
Missing or wrong-sized live or trash uploads block cleanup. The audit
checks byte counts without reading file contents.

With S3, run the command in the [deployed service](docs/deployment.md#server-disk-cleanup)
so it sees the correct bucket, prefix and size cutoff. **Old placement**
marks variants the server no longer uses at that location. After changing
`LBX_S3_MIN_SIZE`, preview and purge to clear those copies from disk,
S3 and the local S3 cache. The active location can fill on first view.
All S3 uploads are protected, including originals, video and trash.

**Filesystem only.** Unused uploads can include full-resolution originals left by an
interrupted sync or an older server. Pause sync and verify your backups
before removing them. Review the expanded preview first.

```sh
./dev lbx audit --data ./data --include-sources -v
./dev lbx audit --data ./data --include-sources --purge
```

Only registered uploads with no live or trash references qualify.
Private and hidden albums count. Untracked uploads are reported and left
alone. After an interrupted cleanup, the report lists any unused database
records whose files are gone separately. The same two flags retire those
records. S3 deployments reject `--include-sources`.

### Running the server

For development the launcher includes Gunicorn. For production use the
[locked image or offline server bundle](docs/deployment.md) and invoke
the installed Gunicorn under a service manager.

```sh
export LBX_DATA_DIR=/srv/lbx/data
export LBX_API_KEY='the api_key from the master’s .lbx/config.json'
/srv/lbx/venv/bin/gunicorn --bind 127.0.0.1:8001 --workers 1 --threads 4 --timeout 180 'lbx.web:create_app()'
```

Put a TLS reverse proxy in front. Set `LBX_PROXY_HOPS=1` only when exactly one
trusted proxy fronts the application and the application port is inaccessible
to clients. The [deployment guide](docs/deployment.md) covers Docker with Caddy and
[existing Apache or nginx installations](docs/deployment.md#using-an-existing-apache-or-nginx-server).
You can also [deploy from a laptop over SSH](docs/deployment.md#deploy-from-a-laptop-over-ssh)
with the checkout and private Compose settings on the laptop.
SQLite uses the portable rollback journal by default; set
`LBX_SQLITE_JOURNAL=WAL` on a local disk that supports SQLite shared memory.

S3-compatible storage is supported through `.[s3]` and `LBX_S3_BUCKET`, optional
`LBX_S3_ENDPOINT`, `LBX_S3_PREFIX`, and the standard AWS credential/region
environment variables. Keep the bucket private: images are served through LBX.
SQLite and smaller images stay on disk. Relative object keys are identical across both
backends, so migrating requires copying objects, not rewriting the database.
The [Hetzner setup guide](docs/hetzner.md) includes a one-photo test from
your Mac and a Docker Compose configuration for the server.

## Limits and verification

The photo upload limit is 128 MiB and the decode limit is 60 megapixels.
Full-library metadata negotiation scales with the collection size. LBX
generates image derivatives on first request. With S3, it prepares local
sizes during upload by default. All delivered images,
including downloads, respect `max_size` and omit source EXIF. In display
mode the full-resolution originals stay on the master.

LBX has no adaptive video streaming, subtree sync, S3 cleanup, visitor
statistics or browser-based administration. The S3 tests use a simulated
SDK client.

```sh
./dev pytest -q
```

[Documentation guide](docs/README.md) lists the current guides.
[Resolved design](docs/design.md) explains the choices and protocol.
[Development notes](docs/development.md) cover the package and browser checks.
