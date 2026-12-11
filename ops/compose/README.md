# Staging releases

The host runs the public data mirror and the release controller. Each release mounts a pinned code directory and the content mirror read-only. The two web slots publish no TCP ports and keep outbound HTTPS available for Zhihu/GitHub OAuth. Nginx reaches the active slot through a Unix socket. Only the staging sandbox database and the slot socket directory are writable. Keep the GitHub status publisher and its credential outside both slots.

The operator installs the controller, Compose file and runner from a reviewed revision. Build the runtime from the repository root with `docker build -f ops/compose/Dockerfile -t goldbach-staging:runtime .`. Set the host paths in the staging environment file. A systemd timer invokes `control.py update` every minute. Each successful candidate records its exact SHA and retains the other slot for rollback.

For a bound three-database site, follow the [staging and production release procedure](THREE_DB_RELEASES.md). A manual hold survives a deploy. Switching the route alone is unsafe for a live writer. For the core SQLite to PostgreSQL migration, use the [staging cutover and rollback runbook](POSTGRES_CORE_CUTOVER.md).

For the older, unbound staging layout, run `sudo systemctl start goldbach-compose-rollback.service` to switch to the preceding healthy slot. The controller holds that rollback until the remote dev SHA changes or the operator runs `sudo systemctl start goldbach-compose-resume.service`.

Production publishes only the projected public SQLite views. Its read-only SSH principal may return the current digest or one immutable compressed bundle. The staging puller skips an unchanged digest and keeps the latest three verified snapshots. Only the isolated business database accepts staging writes.

For a data-only rollback, run `sudo systemctl start goldbach-public-rollback.service`. The puller holds the rejected generation until production advertises a new digest. A failed checksum, broken SQLite image, or failed integrity check leaves the serving database in place.

## Verify CDN delivery on staging

1. On the publishing machine, put the bucket, CDN settings and OSS credentials together in `deploy/.env`. Run `bash deploy/upload-assets.sh --staging` from the release checkout. This builds the frontend and downloads every uploaded file through the CDN to verify its bytes and MIME type.
2. Commit `deploy/web/staging-frontend.sha256` with the frontend change and publish the reviewed revision to `dev`. This file contains the verified bundle hash. The staging server compares it with the local build. If they differ, the full frontend continues to use the site origin until the new build has been published. Individually verified images may still use their existing CDN URLs.
3. Open the [staging health endpoint](https://staging.goldbach.tech/health). Check that `site_revision` matches the deployed commit and that `static_stylesheet_url` contains the published bundle hash. On the [Chinese homepage](https://staging.goldbach.tech/?lang=zh), verify the stylesheet, scripts and mirrored public logos in the browser's Network panel. Logos uploaded to staging use its local database. The staging slot needs no cloud credentials.

The CDN CORS rule for `static.goldbach.tech` should return a single matching `Access-Control-Allow-Origin` for each of `https://www.goldbach.tech`, `https://staging.goldbach.tech` and `https://www.movan.tech`. Test the published `agent-icons.svg` with each request origin. Set the response-header operation to “Add”, disallow duplicate headers and enable origin verification. The staging rankings can retry the sprite on the site origin. [Alibaba Cloud CDN CORS settings](https://help.aliyun.com/zh/cdn/user-guide/configure-cors/)

## Staging analytics host handoff

Analytics stays disabled on staging while `STAGING_ANALYTICS_DSN` is empty. The controller deploys code archives by `dev` SHA using the host-installed Compose file and prebuilt runtime image, and skips an unchanged SHA, so enabling analytics on a staging host requires explicit operator steps:

1. Install the updated `ops/compose/compose.yaml` on the host and rebuild the runtime image (`docker build -f ops/compose/Dockerfile -t goldbach-staging:runtime .`) so it includes `psycopg` and the updated socket runner. The runner must be able to traverse the read-only `/routing` mount and inspect `active.sock` and its target; otherwise it leaves automatic coverage unconfirmed.
2. Provision a staging-only PostgreSQL login granted `ingestor_staging`. Set `STAGING_ANALYTICS_CREDENTIALS_DIRECTORY` in the staging environment file to an absolute, dedicated host directory outside the routing root, `CREDENTIALS_DIRECTORY`, and all shared mounts. Place `analytics-staging.pgpass` (owned by `STAGING_UID`, mode `0600`) and `analytics-staging-ca.pem` (readable by Web) there and remove any old copies from shared credentials. Web mounts the directory read-only at `/analytics-credentials`. Leave `/run/goldbach-analytics-disabled` empty; it is the default bind source when no directory is configured. Set `STAGING_ANALYTICS_DSN` in the same environment file with `sslmode=verify-full` and no inline password.
3. Wait for a new `dev` SHA so `control.py update` starts the inactive slot, verifies `/health` over the slot Unix socket, and swaps `active.sock` (do not bypass candidate checks or edit receipts).
4. Verify end-to-end ingestion beyond `/health`: send a staging page view or click and confirm a staging row lands in `raw.events`. Check that only the active slot writes `raw.event_coverage_slots` and that an interrupted minute is not backfilled after a slot switch or database outage. Run `CALL mart.maintain_events()` under the single host-level `goldbach-analytics-rollup.timer` owner (never inside web slots), and verify the staging Grafana org (`grafana_ro_staging`) reads only staging data. Do not modify production Compose, credentials, or Grafana org 1 during staging rollout.

## Host-level analytics rollup

Configure `/etc/goldbach-web/analytics-rollup.env` for the host timer's `goldbach-analytics-rollup.service`. Its libpq environment passes through only `PGHOST` (one TCP DNS hostname or IPv4 address, no list or Unix-socket path), `PGPORT` (defaults to `5432`), `PGDATABASE`, `PGUSER`, and `PGSSLROOTCERT` (absolute CA path readable by the service's dynamic UID, including parent-directory traversal). Use a plain database name, not a connection string. The unit pins `sslmode=verify-full`; do not set a DSN, `PGPASSWORD`, or `PGPASSFILE` in the environment file.

Install the rollup password file at `/etc/goldbach-web/analytics-rollup.pgpass`, owned by root with mode `0600`. The unit loads it with `LoadCredential`, then copies it as mode `0600` into the service's private runtime directory. `psql` uses that copy as `PGPASSFILE`. This credential is separate from the Web analytics credential directories. Run `goldbach-analytics-rollup.timer` on only one host; it invokes the matching oneshot service hourly and catches up missed activations.
