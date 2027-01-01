# Running LBX behind HTTPS

The simplest deployment is one Python/Gunicorn process with persistent local
SQLite and object storage, behind Caddy. The included Compose example adds no
database service. Start with the demo locally before using your own library.

After `lbx init`, run `lbx estimate /path/to/photos` locally to
[plan storage](../README.md#estimate-server-storage) before sizing the server
volume or bucket. Allow separate space for backups, growth and any old
originals retained after pruning.

The root manifest defaults to `"upload_mode": "original"`. Choose
`"upload_mode": "display"` with a positive `max_size` before the first sync
to store only display JPEGs. Keep full-resolution backups separately.
Existing deployments retain previously uploaded files even after a mode
change. For local storage, [audit the old files](../README.md#audit-server-storage).
To rebuild with a smaller footprint, sync to a fresh data directory
and an empty S3 prefix if applicable. Verify the new gallery and your
backups before retiring the old storage.

1. Point a DNS name at a server with ports 80 and 443 reachable.
2. Install Docker/Compose and clone this repository. Create your master
   and [private profile](../README.md#name-a-library) on your own computer
   using `lbx init`.
3. Copy `.env.example` to `.env` on the server. Set `LBX_DOMAIN` to your DNS name
   and `LBX_API_KEY` to the `api_key` from the master's `.lbx/config.json`.
   Keep the profile on the photo volume. The server only needs the API key.
   Keep `.env` private and outside version control.
4. Run `docker compose up --build -d`.
5. On the owner computer, run `lbx sync /path/to/photos --server https://your.domain`.

Caddy handles certificates. The application port is only exposed on the private
Compose network; `LBX_PROXY_HOPS=1` trusts that one proxy. Do not separately
publish the application port to the internet with this setting. The image uses
an unprivileged user, one Gunicorn worker and four threads. SQLite and media
persist in the `lbx_data` volume. Caddy has separate certificate state volumes.

Source uploads and image decoding can take time. The server timeout is 180
seconds, and Caddy is configured to allow the prototype's 128 MiB request limit.
Larger videos transfer in multiple requests.

## Using an existing Apache or nginx server

Give LBX its own HTTPS host, e.g. `photos.example.org`. Serve it at `/`
because the gallery, media and API use root-relative paths. The existing
web server owns TLS. All requests go through Gunicorn, including media
and the owner API. Keep the object directory outside the document root.

Choose one backend on the same host as the proxy.

- **Container** — set `LBX_API_KEY` in a private `.env` and run
  `docker compose -f compose.backend.yaml up --build -d`. This starts LBX
  alone with the data volume and binds port 8001 to IPv4 loopback.
  Use the same `-f compose.backend.yaml` for maintenance commands below.
- **Native** — install the [server bundle](#versioned-builds-and-offline-installation)
  under a dedicated service account. Configure `LBX_DATA_DIR` for persistent
  storage, supply `LBX_API_KEY` through a private service environment file
  and set `LBX_PROXY_HOPS=1`. Use the [Gunicorn command](../README.md#running-the-server).

Install one virtual host using the matching example. Replace the example
hostname and certificate paths, check the configuration and reload the proxy.

- [nginx](../deploy/nginx.conf) belongs in the `http` context. Use
  `nginx -t`. The example streams uploads and disables proxy caching.
- [Apache 2.4](../deploy/apache.conf) needs `ssl`, `headers`, `proxy` and
  `proxy_http`. Install [apache-proxy.conf](../deploy/apache-proxy.conf)
  in `/etc/apache2/lbx/`. Adjust the access log directory and use
  `apachectl configtest`. In an existing TLS vhost, set
  `RequestHeader set X-Forwarded-Host "photos.example.org"` with your own
  hostname and include the snippet after any legacy redirects. Keep the
  path-only log format from the example.

Both examples allow 128 MiB requests, use a 190-second upstream timeout
and replace forwarded headers. Keep Gunicorn reachable only by the trusted
proxy. The single-hop setting assumes just one proxy supplies the client
address, original host and scheme. Review that assumption before adding
a CDN, load balancer or other proxy. Keep query strings, cookies and
authorization headers out of all access and diagnostic logs. Preserve the
gallery's `private, no-store` and `Set-Cookie` headers.

Verify `https://photos.example.org/_/health` and run
`lbx --server photos.example.org status` with the owner credential.
After the first sync, compare `lbx --server photos.example.org tree --summary`
with the local report. Test a private invitation in a fresh browser. The
redirect should remove the query and the session cookie should be Secure.

### Deploy from a laptop over SSH

The host needs Docker Engine, the proxy and a certificate. Keep the
checkout and a private Compose environment file on the laptop. Verify
the host's SSH key and use a login already authorized to manage Docker.
Create a [Docker context over SSH](https://docs.docker.com/engine/security/protect-access/)
once, replacing the example SSH destination.

```sh
docker context create gallery --docker host=ssh://operator@server.example.org
docker --context gallery info
```

From the LBX checkout on the laptop, create `deploy/.env` once. For
[Hetzner Object Storage](hetzner.md#1-create-a-private-bucket-and-credentials),
copy the example and fill in the owner API key, private bucket, region,
prefix and credentials. Choose a fresh prefix for a new gallery.

```sh
(umask 077 && cp -n deploy/hetzner.env.example deploy/.env)
```

For a **disk-only** deployment, instead create `deploy/.env` with mode
`0600` and just these three lines, substituting the master's API key.

```dotenv
COMPOSE_PROJECT_NAME=lbx
COMPOSE_FILE=compose.backend.yaml
LBX_API_KEY=YOUR_LBX_OWNER_API_KEY
```

Keep the project name stable across releases and hostname changes. It
identifies the named volume on the Docker host. Back up the environment
file securely. Run the following for the initial deployment and updates.
Use a clean checkout of the release you want to publish.

```sh
docker --context gallery compose --env-file deploy/.env config --quiet
LBX_REVISION=$(git rev-parse HEAD) docker --context gallery compose --env-file deploy/.env up --build --wait
docker --context gallery compose --env-file deploy/.env ps
```

Compose selects the files in `deploy/.env`. Keep `COMPOSE_FILE` and
credentials out of the shell environment so they cannot override this
file. Omit `-f` to keep the storage overlay active. The remote engine
builds the image from the [allowed build inputs](../.dockerignore).
The service receives credentials at runtime. The [health check](../compose.service.yaml)
tests HTTP inside the container. With Hetzner, also check bucket access.

```sh
docker --context gallery compose --env-file deploy/.env exec -T lbx python - < deploy/check-s3.py
```

Verify the HTTPS proxy from the laptop. To test before changing DNS,
replace the example address with the server IP and use the real hostname
on the certificate.

```sh
curl --fail --resolve photos.example.org:443:192.0.2.1 https://photos.example.org/_/health
```

After DNS resolves, try a [staged sync](hetzner.md#plan-a-staged-rollout).
Run maintenance commands with the same context and environment file.

## Versioned builds and offline installation

Check the installed application with `lbx --version`. The package version
comes from `pyproject.toml`. The Docker build pins Python and uv and uses
the same wheel builder as a native installation. The final image contains
the runtime packages, Gunicorn, S3 support and `/app/release.json`.
Set `LBX_REVISION` to the Git revision before building with Compose.

To produce a native bundle, use a clean checkout on the same OS, processor
architecture and Python version as the server. The build machine needs uv,
Python with pip and venv, and access to the package index.

```sh
python3 tools/release.py dist/server --revision "$(git rev-parse HEAD)"
```

Add `--s3` for the S3 backend. Choose a new output directory for each
build. The builder checks `uv.lock`, downloads hash-verified binary wheels
and builds LBX with the pinned backend. It tests a clean offline install,
dependency consistency, JPEG and WebP support, the demo and a restored
SQLite catalog. The bundle includes wheels, a hash-locked requirements file
and a release manifest with the target platform and artifact hashes.

Transfer the entire bundle through a trusted channel. To install from it
without a package index, run these commands in the bundle directory.

```sh
python3 -m venv /srv/lbx/venv
/srv/lbx/venv/bin/python -m pip install --no-index --require-hashes --find-links wheels -r requirements.txt
/srv/lbx/venv/bin/python -m pip check
/srv/lbx/venv/bin/lbx --version
```

Use the installed Gunicorn under your service manager. Keep the application,
data directory and master separate. Back up before upgrades.

## S3-compatible objects

For Hetzner, follow the [bucket setup and upload test](hetzner.md).
The base Compose files use filesystem storage. Add the
[Hetzner overlay](../compose.hetzner.yaml) to pass S3 settings to LBX.
For another provider, supply the environment variables below to the
`lbx` service through your own Compose override or service manager.

The Docker image and bundles built with `--s3` include the S3 dependency. Set `LBX_S3_BUCKET` and
provide AWS SDK credentials (for example `AWS_ACCESS_KEY_ID`,
`AWS_SECRET_ACCESS_KEY`, and `AWS_DEFAULT_REGION`) in the application environment.
For another provider set `LBX_S3_ENDPOINT` to its HTTPS endpoint and optionally
`LBX_S3_PREFIX` (default `lbx`). Keep the bucket private. Use a dedicated
prefix for each library. Serving and sync need object read/write/head
permission within that prefix. For fast syncs, also allow listing the
`sources/` prefix. [Cache cleanup](#server-disk-cleanup) needs additional
permissions. SQLite still uses the local volume.

### Choosing the storage split

Storage placement is a server setting. With no `LBX_S3_BUCKET` everything
stays under the data directory. With a bucket configured all uploads go
to S3 and these optional settings apply.

| Variable | Default | Meaning |
| --- | --- | --- |
| `LBX_S3_MIN_SIZE` | `1600` | Any nonnegative integer in pixels, or `sources`. Bounds at or above the number go to S3. |
| `LBX_S3_CACHE_MIB` | `10240` | Any nonnegative integer in MiB for recently viewed S3 images. Set `0` to disable this cache. |
| `LBX_S3_PREWARM` | `1` | `1` prepares local photo sizes during upload. `0` waits for the first request. |

#### Which sizes go where?

The cutoff selects among [existing image sizes](../README.md#uploads-and-display-limits).
It never creates a size. LBX first caps each requested bound at the root
manifest's `max_size` and combines equal bounds. Placement uses that bound
even when the photo itself is smaller. With the default `max_size` of 2400,
the following splits apply to every configured image format.

| `LBX_S3_MIN_SIZE` | Local variants (px) | S3 variants (px) |
| --- | --- | --- |
| `0`–`480` | None | 480, 800, 1600, 2400 |
| `481`–`800` | 480 | 800, 1600, 2400 |
| `801`–`1600` | 480, 800 | 1600, 2400 |
| `1601`–`2400` | 480, 800, 1600 | 2400 |
| Above `2400` or `sources` | 480, 800, 1600, 2400 | None |

Use `sources` to keep all variants on disk regardless of future cap changes.
The uploaded sources still live in S3. For example, with `"max_size": 1500`
and the default cutoff, the only bounds are 480, 800 and 1500, all local.
With a cutoff of 1500, that last size goes to S3.

#### Enable prewarming or change the cutoff

**Prewarming is on by default with S3.** To enable it explicitly, set
`LBX_S3_PREWARM=1` in the server environment. Use `0` to disable it.
For the [laptop deployment](#deploy-from-a-laptop-over-ssh), edit
`deploy/.env`. For Compose on the server, edit its `.env`. For example,
these settings prepare 480 and 800 px variants during each new photo
upload with the default manifest.

```dotenv
LBX_S3_MIN_SIZE=1600
LBX_S3_PREWARM=1
```

Apply the changes with [Compose up](https://docs.docker.com/reference/cli/docker/compose/up/).
A plain restart retains the container's previous environment. From the
laptop, substitute your Docker context for `gallery`.

```sh
docker --context gallery compose --env-file deploy/.env up --wait lbx
```

For Compose in the server checkout use `docker compose up --wait lbx`.
For a native service, update its environment and restart the service.

Prewarming generates each local size and configured format while the
server has the uploaded photo decoded. It trades CPU during sync for
fewer S3 reads on first view. With `sources`, it prepares every size.
With `0` as the cutoff, there are no local sizes to prepare. The separate
LRU cache for S3 sizes fills only on request.

**Changing the cutoff leaves existing objects in place.** No master
sync is needed. New requests follow the new placement. For example,
with the default manifest and original uploads, consider the 1600 px image.

| Change | What happens on the next request |
| --- | --- |
| Raise `1600` to `2400` | LBX checks disk. On a miss it reads the source from S3, renders the variant and saves it on disk. The old S3 variant remains. |
| Lower `2400` to `1600` | LBX checks the local S3 cache, then S3. On a miss it renders from the source and saves the variant in S3. The old disk variant remains. |

An eligible display JPEG can serve directly from the S3 upload. The local
store keeps a separate stripped copy when that bound belongs on disk.
Switching back can reuse existing copies. Enabling prewarming or repeating
sync leaves already uploaded photos alone. Missing variants fill on demand.
Allow for both copies until you [purge old variants](#server-disk-cleanup).
Estimates assume an empty server.

#### Preview placement and capacity

Check the effective bounds for your own manifest without encoding photos.

```sh
./dev lbx my-photos estimate --s3-min-size 1500 --sample 0
```

Use [`estimate --s3`](../README.md#estimate-server-storage) on the master
before provisioning. The planner uses the defaults above and reads the
three settings from its own environment. Either `--s3-min-size` or
`--s3-cache-mib` overrides its corresponding variable and implies `--s3`.
Setting `LBX_S3_BUCKET` locally also selects S3 estimates. LBX never reads
the remote server's environment or contacts the bucket to estimate space.

The first sync includes prewarmed disk variants. The full estimate counts
all configured sizes and reserves the smaller of the local cache budget and
the estimated cacheable bytes. Display JPEGs reused at multiple S3 sizes
share one cache entry. Each matching local size needs a separate copy.
With `--sample 0`, photo variants and the cache are excluded. With
`--video`, playback and selected original backups go to S3 and upload
staging stays on disk. Video previews and their variants are excluded.

The budget covers rendered image bytes in `s3-cache.sqlite3`, a disposable
least-recently-used cache for the S3 sizes. Allow extra room for SQLite
overhead, temporary uploads, the catalog and local variants under
`objects/variants/`. Full-resolution uploads are never put in this cache.
A restart applies a smaller budget.

#### Video storage

For [video sync](../README.md#publish-videos), install FFmpeg only on
the master. The server stages uploads in `<data>/uploads/` even with S3.
Use **Temporary upload space** in [`estimate --video`](../README.md#plan-video-storage)
to size this directory for the largest single upload. With filesystem
storage, the final copy also occupies space during the write. An
interrupted upload leaves a resumable `.part` file.
While sync is stopped you can discard abandoned parts to reclaim space.
The next transfer of that file will start at zero.

Posters, playback MP4s and optional original backups are source objects.
To locate a backed-up original, run this query on a copy of the published
database. An empty original hash means the gallery only retained playback
and a poster for this entry.

```sql
SELECT m.album, m.filename, v.original_hash
FROM videos AS v JOIN media AS m ON m.id = v.media_id
ORDER BY m.album, m.filename;
```

Look for a nonempty hash under `sources/<first two hex digits>/<full hash>`
in the bucket prefix or filesystem object directory. Save that object using
the recorded filename. Keep the database and object backups together.

Playback uses S3 byte ranges directly. It bypasses the image cache and the
pixel cutoff. Keep the bucket private. The 8 MiB upload chunks fit the
sample proxy limits. Allow enough time for the final request to hash the
whole file and transfer it to the bucket.

#### Moving sources between disk and S3

To migrate existing filesystem objects, pause sync and copy
`/data/objects/sources/` to the chosen S3 prefix under `sources/`. Preserve
the shard directories. Then switch the environment and restart.
Copy the SQLite backup when moving servers. The reverse operation copies the
prefix contents into the new filesystem object root. Derivatives are disposable;
source objects and backups of the private profile are essential.

## Server disk cleanup

Run `audit` in the running LBX container after applying storage changes.
It uses the container's current environment and the published catalog.
For a [laptop deployment](#deploy-from-a-laptop-over-ssh), substitute your
Docker context for `gallery`. For Compose on the server, omit
`--context gallery` and `--env-file deploy/.env`.

```sh
docker --context gallery compose --env-file deploy/.env exec lbx lbx audit --data /data
```

With S3, check the reported bucket, prefix, cutoff and selected bytes on disk, in
S3 and in the local LRU cache. Add `-v` to inspect individual keys. The
audit needs permission to list both `sources/` and `variants/v1/` inside
the library's prefix. Only purging S3 variants requires
[`s3:DeleteObject`](https://docs.aws.amazon.com/boto3/latest/reference/services/s3/client/delete_objects.html)
on `<prefix>/variants/v1/*`. No delete permission on `sources/` is needed.
Keep each prefix exclusive to one catalog.

Pause owner syncs and backups before purging. A purge holds the SQLite
write lock, rechecks the published revision and verifies the sizes of all
live and trash uploads before deleting anything.

```sh
docker --context gallery compose --env-file deploy/.env exec lbx lbx audit --data /data --purge
```

**Old placement** includes copies at the previous cutoff's location, even
if the new location has yet to fill. The server can recreate a missing
variant from the uploaded source. Cleanup preserves intentional disk copies
of display JPEGs and active LRU entries for S3 sizes. A failed batch can
leave a partially completed purge. Run the preview again before retrying.
Reported sizes count image bytes. SQLite overhead and previous object
versions can affect the space reclaimed.

On filesystem deployments only, [`--include-sources`](../README.md#audit-server-storage)
also selects registered uploads with no live or trash references. Verify
your master and backup copies before combining it with `--purge`.

## Backups and recovery

Restart the updated server before syncing. It creates the SQLite trash
table on startup. Pruning and replacing media preserve the old filenames
and object references there. Keep the database with its corresponding
objects, including any S3 sources. Trash never expires automatically.

Back up the entire master, including `manifest.json` and the hidden
`.lbx/config.json`. The profile includes owner and viewer keys. Protect
this backup accordingly. Restoring the master alone lets you recreate
the gallery with the same media URLs for identical uploads. Recreate
any optional [local name](../README.md#name-a-library) on the new computer.
New server sessions will require sharing links again.

For a fast server backup, stop owner syncs, then:

```sh
docker compose exec lbx lbx backup --data /data --output /data/backup.sqlite3
```

Copy `backup.sqlite3` and the `objects/` tree out of the volume, or copy the
private bucket prefix when using S3. Use a temporary container/mount or your
normal volume backup tools. Resume sync only after the pair is captured.
Never back up a live WAL database by copying only `lbx.sqlite3`.

For recovery, stop the application, put the snapshot at `/data/lbx.sqlite3`,
restore the object keys, ensure the files are owned by UID 10001, and restart.
Do not leave old `-wal` or `-shm` companions beside a restored snapshot. Retain
the same API key, site identity, and viewer credentials. Or use an empty data
volume and sync the master again. Rebuilding never requires the hash cache.

Public content is anyone's to view; private content requires every private
ancestor's access. All delivered image responses are private/no-store so changes
to sharing rules are checked each time. The reverse proxy must preserve this
behavior: do not put a public cache in front of private images. The Caddy
example does not enable request access logging, which also keeps invitation
tokens out of query-string access logs. Application requests from the CLI use
the owner token in a header, never the URL.

Use `docker compose logs` for startup errors and `/_/health` for a minimal
liveness check. Authenticated `lbx status` reports the revision, counts, and
last sync time. Retain backups when changing prototype versions.
