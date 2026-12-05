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
