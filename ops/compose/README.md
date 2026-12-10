# Staging releases

The host runs the public data mirror and the release controller. Each release mounts a pinned code directory and the content mirror read-only. The two web slots publish no TCP ports and keep outbound HTTPS available for Zhihu/GitHub OAuth. Nginx reaches the active slot through a Unix socket. Only the staging sandbox database and the slot socket directory are writable. Keep the GitHub status publisher and its credential outside both slots.

The operator installs the controller, Compose file and runner from a reviewed revision. Build the runtime from the repository root with `docker build -f ops/compose/Dockerfile -t goldbach-staging:runtime .`. Set the host paths in the staging environment file. A systemd timer invokes `control.py update` every minute. Each successful candidate records its exact SHA and retains the other slot for rollback.

Run `sudo systemctl start goldbach-compose-rollback.service` to switch to the preceding healthy slot. The controller holds that rollback until the remote dev SHA changes or the operator runs `sudo systemctl start goldbach-compose-resume.service`.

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
2. Provision a staging-only PostgreSQL login granted `ingestor_staging`, place its password in `${CREDENTIALS_DIRECTORY}/analytics-staging.pgpass` (mode `0600`) and the database CA in `${CREDENTIALS_DIRECTORY}/analytics-staging-ca.pem`, and set `STAGING_ANALYTICS_DSN` in the staging environment file with `sslmode=verify-full` (no inline password).
3. Wait for a new `dev` SHA so `control.py update` starts the inactive slot, verifies `/health` over the slot Unix socket, and swaps `active.sock` (do not bypass candidate checks or edit receipts).
4. Verify end-to-end ingestion beyond `/health`: send a staging page view or click and confirm a staging row lands in `raw.events`. Check that only the active slot writes `raw.event_coverage_slots` and that an interrupted minute is not backfilled after a slot switch or database outage. Run `CALL mart.maintain_events()` under the single host-level `goldbach-analytics-rollup.timer` owner (never inside web slots), and verify the staging Grafana org (`grafana_ro_staging`) reads only staging data. Do not modify production Compose, credentials, or Grafana org 1 during staging rollout.
