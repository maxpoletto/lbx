# Hetzner Object Storage for LBX

LBX keeps the SQLite catalog and temporary upload space on the server.
The private bucket holds uploads and large variants. By default LBX keeps
480 and 800 px variants on local disk and allows 10 GiB for recently viewed
large images. The server checks access and serves images through LBX.
Only the server needs Hetzner credentials.

This guide starts with a small test on your Mac, then shows a deployment on
a Linux server. You can skip the Mac test. Use a separate server data
directory and bucket prefix for each library.

## 1. Create a private bucket and credentials

1. In [Hetzner Console](https://console.hetzner.com/), open a project.
   Consider a dedicated project for LBX. By default a pair of S3 keys has
   access to [every bucket in that project](https://docs.hetzner.com/storage/object-storage/faq/s3-credentials/).
2. Under **Object Storage → Create Bucket**, choose a location near your
   LBX server, pick a unique name and select **Private**. Review the charges
   and confirm. [Hetzner's bucket guide](https://docs.hetzner.com/storage/object-storage/getting-started/creating-a-bucket/)
   illustrates the steps. [Billing](https://docs.hetzner.com/storage/object-storage/overview/#pricing)
   starts with the first bucket, even if it is empty.
3. Under **Security → S3 Credentials → Generate credentials**, give the
   key pair a description such as `lbx-server`. Save the access key and
   secret in your password manager before closing the dialog. The
   [secret is shown only once](https://docs.hetzner.com/storage/object-storage/getting-started/generating-s3-keys/).
   Use a separate pair for the Mac test so you can revoke it afterwards.

Use the region of the **bucket**. Keep the bucket name out of the
[service endpoint](https://docs.hetzner.com/storage/object-storage/overview/#available-endpoints).

| Location | Region | Endpoint |
| --- | --- | --- |
| Falkenstein | `fsn1` | `https://fsn1.your-objectstorage.com` |
| Nuremberg | `nbg1` | `https://nbg1.your-objectstorage.com` |
| Helsinki | `hel1` | `https://hel1.your-objectstorage.com` |

## 2. Try one bundled photo from your Mac

Run these commands from the LBX checkout. Use a fresh test directory.
If `~/lbx-s3-test` exists, choose a different path in both terminals.

```sh
trial="$HOME/lbx-s3-test"
mkdir -m 700 "$trial"
./dev lbx init "$trial/master" --server http://127.0.0.1:8011
mkdir "$trial/master/sample"
cp lbx/demo_assets/10.jpg "$trial/master/sample/"
./dev lbx --root "$trial/master" access show sample --apply
```

In a text editor, create `~/lbx-s3-test/credentials` with the following
[Boto3 profile](https://docs.aws.amazon.com/boto3/latest/guide/credentials.html).
Replace both values with your test keys. Keep this file outside the master.

```ini
[lbx-hetzner]
aws_access_key_id = YOUR_HETZNER_ACCESS_KEY
aws_secret_access_key = YOUR_HETZNER_SECRET_KEY
```

In the same terminal, replace the bucket name and region, then start the
server on loopback. The subshell confines these settings to the test.

```sh
chmod 600 "$trial/credentials"
(
  unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN
  export AWS_SHARED_CREDENTIALS_FILE="$trial/credentials"
  export AWS_PROFILE=lbx-hetzner
  export AWS_DEFAULT_REGION=fsn1
  export LBX_S3_ENDPOINT="https://${AWS_DEFAULT_REGION}.your-objectstorage.com"
  export LBX_S3_BUCKET=your-unique-bucket
  export LBX_S3_PREFIX=lbx-test
  ./dev lbx --root "$trial/master" serve --port 8011 --data "$trial/server"
)
```

In a **second terminal**, also from the checkout, run

```sh
trial="$HOME/lbx-s3-test"
./dev lbx sync "$trial/master" --dry-run
./dev lbx sync "$trial/master"
./dev lbx sync "$trial/master"
```

The first sync uploads one photo. The second should report that the server
is up to date. Open [the sample album](http://127.0.0.1:8011/sample) and
click the photo. In the Hetzner Console, verify that `lbx-test/sources/`
contains the upload. Look under `~/lbx-s3-test/server/objects/variants/` for
the 800 px image and in `lbx-test/variants/` for a requested large image.
The local catalog is `~/lbx-s3-test/server/lbx.sqlite3`. A successful dry
run alone cannot confirm that writes work.

Stop the test server with Ctrl-C. You can now revoke the test keys and
remove only the `lbx-test/` objects in the console. An empty bucket can
still incur charges.

## Plan a staged rollout

On the master, use `./dev lbx my-photos album 2018` and choose **none**
for **Synchronize** to leave a whole year out. This sets `"sync": []`
in that directory's manifest. Repeat for other collections or albums.
Keep the root selection nonempty. LBX skips everything below an excluded
directory, including any child overrides. Hidden and private albums still
upload unless excluded.

```sh
./dev lbx my-photos tree --summary
./dev lbx my-photos estimate --s3
./dev lbx my-photos estimate --s3 --video
```

Match the [placement settings](deployment.md#choosing-the-storage-split)
to your intended deployment. Once the server is running, start with
`sync --server https://photos.example.org --dry-run`. Check the selection
and visibility, then repeat without `--dry-run`. To add a year, restore
its previous **Synchronize** choice (**inherit** if previously unset) and
repeat. Each sync sends the complete selected catalog and transfers only
missing uploads. Excluding a previously published directory requests its
removal. Ordinary sync stops for [review](../README.md#review-removals).

## 3. Configure a Linux server with Docker Compose

If the host already runs Apache or nginx, you can
[deploy directly from your laptop over SSH](deployment.md#deploy-from-a-laptop-over-ssh)
using [deploy/hetzner.env.example](../deploy/hetzner.env.example).
Continue with [publishing](#4-publish-from-the-master) after that setup.
The instructions below run Compose from a checkout on the server.

Follow the [HTTPS deployment prerequisites](deployment.md#running-lbx-behind-https)
for DNS, Docker and your reverse proxy. Start with an empty server data
volume and a new prefix. For an existing local gallery, first
[copy its objects](deployment.md#s3-compatible-objects) while sync is paused.
Changing the configuration alone leaves existing files behind.

Create or edit `.env` in the server checkout. Run `chmod 600 .env` and
keep it out of version control. The following uses Caddy.
Replace the sample values. The LBX API key is the `api_key` from your
**real** master’s [private profile](../README.md#name-a-library) in
`.lbx/config.json`.
The two S3 keys come from Hetzner.

```dotenv
COMPOSE_FILE=compose.yaml:compose.hetzner.yaml
LBX_DOMAIN=photos.example.org
LBX_API_KEY=YOUR_LBX_OWNER_API_KEY
LBX_S3_BUCKET=your-unique-bucket
LBX_S3_PREFIX=my-photos
LBX_S3_MIN_SIZE=1600
LBX_S3_CACHE_MIB=10240
LBX_S3_PREWARM=1
HETZNER_S3_REGION=fsn1
HETZNER_S3_ACCESS_KEY=YOUR_HETZNER_ACCESS_KEY
HETZNER_S3_SECRET_KEY=YOUR_HETZNER_SECRET_KEY
```

Change [the storage split](deployment.md#choosing-the-storage-split)
with `LBX_S3_MIN_SIZE` and `LBX_S3_CACHE_MIB`. Prewarming is on by
default. Set `LBX_S3_PREWARM=1` to prepare local images on new photo
uploads or `0` to wait for the first request. See
[applying changes and switching cutoffs](deployment.md#enable-prewarming-or-change-the-cutoff).

For [an existing Apache or nginx proxy](deployment.md#using-an-existing-apache-or-nginx-server),
set `COMPOSE_FILE=compose.backend.yaml:compose.hetzner.yaml` and omit
`LBX_DOMAIN`. The [Hetzner overlay](../compose.hetzner.yaml) derives the
endpoint and passes storage credentials only to the LBX service.
[Compose combines both files](https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/).
Use plain `docker compose` commands in this directory. An explicit `-f`
overrides `COMPOSE_FILE` and can accidentally omit the storage settings.

```sh
docker compose config --quiet
docker compose up --build -d
docker compose exec -T lbx python - < deploy/check-s3.py
```

Check that the output names your production endpoint, bucket and prefix.
The check uses the default Hetzner key permissions and reads bucket metadata.
Avoid sharing the output of plain `docker compose config`, which includes secrets.

## 4. Publish from the master

Run these commands on the Mac. Check the master’s server URL first.
`library set` changes the destination of future syncs.

```sh
./dev lbx library list
./dev lbx library set my-photos --server https://photos.example.org
./dev lbx my-photos tree --summary
./dev lbx my-photos sync --dry-run
```

Check visibility and upload size before running `./dev lbx my-photos sync`.
Use `"upload_mode": "original"` in the root manifest to store originals.
In display mode the bucket gets resized JPEGs. Hidden albums also upload.
After sync, check `my-photos/sources/` in the bucket. Large variants appear
under `my-photos/variants/` on demand, except when a display upload can be
reused. Keep separate backups of your originals.

With video enabled, verify that a private video plays and that seeking near
the end works. A request to `/_/video/<album>/<filename>` with a byte range
should return HTTP 206 in the browser's network panel. Allow local disk
space for [upload staging](deployment.md#choosing-the-storage-split).

For 64 or more known sources LBX uses a paginated listing under
`sources/` to check for missing objects. Allow the server to list that
prefix. With listing denied LBX falls back to one HEAD per source, which
can exceed the 180-second client timeout on large libraries.

Back up [SQLite and the source objects](deployment.md#backups-and-recovery)
together. Variants can be rebuilt. Preview removals with `sync --prune`. Confirming with
`sync --prune --apply` keeps the objects in the bucket and records their
names and hashes in the server's SQLite trash.

After changing the size cutoff, [preview and purge redundant variants](deployment.md#server-disk-cleanup)
with `lbx audit`. This keeps uploaded sources and removes obsolete variants
from the bucket, disk and local S3 cache. With
[Hetzner versioning](https://docs.hetzner.com/storage/object-storage/howto-protect-objects/protect-versioning/),
older versions can still occupy space. LBX leaves those versions alone.
