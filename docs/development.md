# Working on LBX

```sh
./dev pytest -q
./dev lbx demo
```

The demo and `lbx serve` default to port 8001; both accept `--port 9000` for
testing. Set `LBX_BASE_URL=http://127.0.0.1:9000` when running the browser smoke
test against that port. The demo profile records the chosen URL so generated
invitation links point to the same server.

## Checking changes

Ruff and coverage.py are development dependencies. Run these checks from the
repository root. The coverage run executes pytest and records Python statements
and branches in the `lbx` package.

```sh
./dev ruff check
./dev ruff format --check
./dev coverage run -m pytest -q
./dev coverage report -m
```

Use `./dev ruff format` to apply the formatter. The optional Chromium check
below exercises the JavaScript and responsive layouts separately.

## Development environment

`dev` is a POSIX shell launcher for macOS and Linux. It runs `uv` with locked
dependencies and all development extras. Its `UV_PROJECT_ENVIRONMENT` is in
the host's cache, separated by OS, architecture, and checkout path. The default
is `~/Library/Caches/lbx/venvs/` on macOS and `~/.cache/lbx/venvs/` on Linux;
`XDG_CACHE_HOME` and an explicit `UV_PROJECT_ENVIRONMENT` override are honored.
Run `./dev python -c 'import sys; print(sys.executable)'` to see the interpreter.
No shared `.venv` is required. Direct `uv run`/`uv sync` commands use `.venv`
unless you set `UV_PROJECT_ENVIRONMENT` yourself.

When sharing the source directory between macOS and a Linux VM, use
separate virtual environments. A virtual
environment created there contains host-specific interpreter paths and native
packages, so copying it or repointing its Python symlink does not make it
portable. Recreate environments on each host; share `pyproject.toml` and
`uv.lock`. The README also provides a pip setup outside the shared tree.

## Code layout

The runtime is entirely Python plus browser-native JavaScript. `lbx/library.py`
validates manifests and builds snapshots. `snapshot.py` checks the projected
tree at negotiation and commit, including inherited access rules. `db.py`
owns the schema and transactions. `storage.py` handles portable object keys
and `images.py` inspects and renders photographs. `web.py` serves pages and
the owner API. `cli.py` dispatches owner commands and `profiles.py` matches
the root manifest's `site_id` to the private profile under `.lbx` and to
optional local name mappings. `access.py` evaluates permissions on
both inventories and published revisions. `sharing.py` handles the guided
workflow and invitations. `grants.py` validates a complete batch before
replacing each selected manifest. `picker.py` handles terminal selection.
`album.py` and `sharing.py` use prompt_toolkit for interactive completion.
Access commands require explicit arguments on pipes. The editor and scanner share
filename filter matching. `credentials.py` handles viewer key expiry and token
hashing. Network requests can use an API key override without saving it
to the profile.
`estimate.py` shares the scanner's inventory and the server's image encoders
to estimate storage locally. Tests compare the estimates for a complete
sample against the actual sizes of distinct objects in the filesystem store.
Templates and static assets ship in the Python package.

## Test coverage

The pytest suite uses isolated temporary libraries and SQLite databases. It
exercises initialization with existing configuration, protected credentials,
optional album manifests, filename defaults, inheritance/validation, upload
failures, deduplication, stable identity after rebuilding, transaction/revision
checks, deletion previews, batched preflight diagnostics before hashing/upload,
the sync CLI, empty-server setup, safe Markdown, nested privacy and revocation, variants/EXIF,
FTS updates, aliases, pagination, backups, and storage contracts. The optional
S3 test uses a fake SDK client, with no cloud credentials or network calls.
The sync tests send the CLI's HTTP requests through Flask's test client so
they exercise headers, request bodies and response handling without a socket.
Demo tests seed the bundled photos in a temporary directory and check that
restarting preserves edits and credentials.

An optional browser smoke test uses Playwright against the running demo:

```sh
npm install --no-save playwright
npx playwright install chromium
node tools/browser-smoke.cjs
```

Set `LBX_BASE_URL` for another local port and `LBX_DEMO_DIR` for another demo
directory. If necessary, `LBX_BROWSER_PATH` chooses an installed Chromium and
`LBX_PLAYWRIGHT_MODULE` chooses a Playwright module path. It covers desktop and
390-pixel mobile navigation, home page previews, the lightbox, keyboard shortcuts,
details, sorting, search suggestions, private invitations, and logout. It
rejects JavaScript errors and remote asset requests, and writes screenshots
under `/tmp/lbx-*.png`.

With the same Playwright setup, run the scrolling tests against a temporary
105-photo album and a collection spanning four batches of cards. This
command starts its own local server and checks desktop and mobile browsing,
Back navigation, the lightbox, retries, library changes and the page links
available without JavaScript. Keyboard tests follow a tag across batches,
return to the active card, reopen a photo outside the first batch and check
that the shortcuts dialog leaves the viewer in place. Select mode tests
move through collections, tags, albums and photos. With viewport preloading
disabled, they check that the cursor can fetch a missing part of a row and
move between batches in both directions.

```sh
LBX_BROWSER_TESTS=1 ./dev pytest -q tests/test_photo_batches.py
```

`LBX_SQLITE_JOURNAL=DELETE` (default) works on filesystems without SQLite shared
memory support, including this sandbox's mounted workspace. `WAL` is available
for a server with a supported local disk; the Docker image selects it. Test
databases under `/tmp` can exercise either mode. No tests need private user
photos, AWS credentials, or externally hosted demo images.

Progress events are separate from terminal rendering. Scanning inventories
supported, included files with their stat data before hashing, reports cached
files separately, and rejects changes between inventory and hash reuse. TTYs
show live byte-weighted bars and ETAs. The default sync display shares one
line across phases and disappears on redirected stderr. `doctor` and
`sync --verbose` keep phase summaries when redirected.
Uploads count unique missing sources and advance after server acknowledgement,
including decoding/storage time. Image verification has a separate phase, and
negotiation/publication have explicit status messages. Failed phases stay
incomplete; upload errors name the source path even if the terminal line was
too narrow to show it. Pseudo-terminal checks also cover live HTTP upload ETA,
cached retries, and offline image verification.
`--no-progress` disables progress without hiding validation errors.

## HTTPS proxy checks

On Linux, put `openssl`, `apache2`, `nginx` and `caddy` on PATH and run
`LBX_PROXY_TESTS=1 ./dev pytest -q tests/test_proxies.py`. Set
`LBX_APACHE_MODULES` if modules live outside `/usr/lib/apache2/modules`.
Use `-k nginx`, `-k apache` or `-k caddy` for one proxy. Tests launch
unprivileged processes on ephemeral loopback ports using temporary TLS
certificates. Allow 512 MiB of temporary space. Each test publishes a
128 MiB file, checks forwarded headers, redeems a private invitation,
downloads a photo, revokes access, syncs and checks the logs for tokens.

## Releases

Use major, minor and patch versions. During 0.x, put incompatible CLI
changes in minor releases and keep patches compatible. The application,
manifest and API versions are independent. Document format requirements,
backups and recovery for any database changes.

Update package constraints in `pyproject.toml` and refresh `uv.lock` with
`uv lock --upgrade-package NAME`. Review the lock diff and the pinned
builder, Python and proxy versions. Run the tests and build the
[offline bundle](deployment.md#versioned-builds-and-offline-installation)
on each target, including an S3 build. Keep downloaded dependencies out
of Git. Record the source revision, tag the tested version and deploy the
tested image by digest. Keep the prior release and matching backups
available through the upgrade.

## Video tests

Run `./dev pytest -q tests/test_video.py tests/test_video_sync.py` to check
inventory, weighted estimates, posters, resumable uploads, range reads,
access checks and cleanup. The integration test
uses `ffmpeg` and `ffprobe` from PATH to generate an AVI and check its
H.264/AAC playback copy. It skips when the tools are absent. Use an
FFmpeg build with libx264 for the integration test and conversion trials.

With `LBX_BROWSER_TESTS=1` and Playwright configured, the mixed-album
test checks the viewer and downloads at desktop and mobile sizes. It
also exercises playback and seeking if Chromium supports H.264. When
FFmpeg is installed, the HTTPS proxy test includes an original larger
than 128 MiB and checks a private seek after revoking the key.

On a Mac, use `./dev lbx benchmark ./photos --video --sample 4` to exercise
both encoders. The Linux tests simulate the VideoToolbox invocation and
check that a hardware failure preserves the software results.

## Display upload measurements

Run `./dev lbx benchmark ./photos --sample 24 --jobs 1 2 4 6 8` to compare
conversion speeds on the master machine. The command uses the same encoder
as sync and leaves the library untouched. For end-to-end tests, time a real
sync to a fresh temporary server directory for each run. Reusing a populated
server skips conversions. A dry run omits transfer and server processing.

The reference benchmark used a six-CPU ARM Linux VM, Python 3.14,
and 16 synthetic 6000 × 4000 JPEGs made by tiling the bundled photos and
saving at qualities 92 and 95. The files totaled 125 MiB. Each trial used
`sync --rehash --no-progress`, display uploads capped at 2400 px, a fresh
loopback Flask server, and memory-backed temporary storage. The table shows
medians of three runs per worker count, including validation and publication.

| Workers | Seconds | Photos/s |
| ---: | ---: | ---: |
| 1 | 5.76 | 2.78 |
| 2 | 3.48 | 4.60 |
| 3 | 2.41 | 6.64 |
| 4 | 2.04 | 7.84 |
| 6 | 1.68 | 9.55 |

Four workers were about 2.8 times as fast as one. Increasing to six gained
another 22% throughput and raised peak memory for the combined client and
server process from about 680 to 990 MiB. The default caps concurrency at
four to leave memory for larger photos. Disk, network, CPU, and image mix
can change the best setting.
