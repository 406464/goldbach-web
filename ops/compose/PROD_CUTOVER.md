# Production Dual-Slot Cutover & 0.1s Rollback Runbook (`47.108.30.3`)

> **Three-database cutover.** The slot and legacy rollback commands below only change code or routing. Once a writable three-database set is bound, stop automatic releases, drain writers with the [maintenance procedure](../../docs/phase1-maintenance.md) and [verify a full checkpoint](../../docs/phase1-recovery.md). Never switch directly to a legacy slot, legacy service or a pre-cutover snapshot. Confirm code and data compatibility before re-opening.

For ordinary releases after migration, see the [staging and production three-database release procedure](THREE_DB_RELEASES.md). It requires a one-time host opt-in, validates the CI-gated main release and preserves manual maintenance. Merging code does not enable it.

## Architecture
- **Pre-warmed isolated directory**: `/opt/goldbach-web-compose/` (completely separate from legacy `/opt/goldbach-web/`).
- **Image**: `goldbach-prod:runtime` (built from `Goldbach-Proofs/goldbach-web` `main`, `mem_limit: 1024m`, `read_only: true`, `network_mode: host` for loopback proxy `127.0.0.1:7890` to `github.com` OAuth while binding zero TCP ports — inbound enters solely via the bind-mounted Unix socket).
- **Dual slots**: `blue` (`/opt/goldbach-web-compose/blue/site.sock`) and `green` (`/opt/goldbach-web-compose/green/site.sock`), switched atomically via `/opt/goldbach-web-compose/active.sock` (~0.1s).

## Analytics

Analytics is disabled while `PROD_ANALYTICS_DSN` is empty. To opt in, set `PROD_ANALYTICS_DSN` in `prod.env` with `sslmode=verify-full` and no inline password, and set `PROD_ANALYTICS_CREDENTIALS_DIRECTORY` to an absolute, dedicated host directory. Put `analytics-prod.pgpass` (owned by `PROD_UID`, mode `0600`) and `analytics-prod-ca.pem` (readable by Web) there. Web mounts it read-only at `/analytics-credentials`. Keep the directory outside `CREDENTIALS_DIRECTORY`, `ASSET_CREDENTIALS_DIRECTORY`, the routing root, and all other shared mounts; remove any old copies from shared credentials before enabling. The assets job runs as the same UID, so file permissions alone do not isolate these credentials. Leave `/run/goldbach-analytics-disabled` empty; it is the default bind source when no directory is configured.

Web mounts `${COMPOSE_ROOT:-/opt/goldbach-web-compose}` read-only at `/routing`. This must be the parent of `active.sock`, `blue/`, and `green/`; if using a non-default layout, pass `COMPOSE_ROOT` in `prod.env`. Keep `active.sock` relative (`blue/site.sock` or `green/site.sock`), so the target resolves under `/routing` inside either slot. Before enabling analytics, verify that `stat -L` reports the same device and inode for `/routing/active.sock` and `/socket/site.sock` inside the active Web container, that they differ inside the standby container, and that the comparison reverses after a health-gated switch. The writer does not confirm coverage without this route proof.

## OSS and CDN

Install the reviewed `compose.prod.yaml` and rebuild the production runtime image before enabling the publishers in the production environment file. Set `GOLDBACH_PUBLISH_ASSETS=1` for the frontend and `GOLDBACH_UPLOADS_CDN=1` for moderated logos. The `assets` job verifies the release through CDN and writes its commit receipt to the candidate slot. With `GOLDBACH_PUBLISH_ASSETS=0` and `GOLDBACH_STATIC_CDN=1`, the job verifies a preuploaded release using only public reads. Before exposing `site.sock`, the runner probes both `www.goldbach.tech` and `www.movan.tech` on a private candidate socket and compares their `static_stylesheet_url` to the receipt. Either probe failing keeps the candidate out of service. The running slot and its receipt remain available for rollback. To serve origin URLs while completing outstanding withdrawals, set both `GOLDBACH_STATIC_CDN=0` and `GOLDBACH_IMAGE_CDN=0` and keep the logo worker enabled. [Credentials, RAM scopes and local verification](../../README.md#public-images-and-frontend-releases)

## Stage B Cutover (Low-Traffic Window, After Team Rehearsal)
1. Run an immediate consistent SQLite backup & verify:
   ```bash
   sudo systemctl start goldbach-db-backup.service
   sudo /usr/bin/python3 /usr/local/sbin/goldbach-db-backup.py --verify-latest
   ```
2. Back up live Nginx site config:
   ```bash
   sudo cp -a /etc/nginx/sites-enabled/goldbach.tech /var/backups/goldbach.tech.pre-compose.bak
   ```
3. Ensure `ops/content.py` (`goldbach-data.timer`) refreshes `/opt/goldbach-web-compose/data` (catalogue + `verified-imports.json` + `fact-graph.sqlite`), set `STATE_DIRECTORY=/var/lib/goldbach-web`, `CREDENTIALS_DIRECTORY=/etc/goldbach-web`, `GOLDBACH_GITHUB_CLIENT_ID`, `GOLDBACH_INITIAL_ADMIN_PROFILE`, and `GOLDBACH_SHARED_REWARDS=0` in `/etc/goldbach-web-compose/prod.env`, start the `blue` slot, and verify `/health` over `/opt/goldbach-web-compose/blue/site.sock`.
4. Stop & disable legacy `goldbach-site-release.timer` and stop (do NOT delete) legacy `goldbach-web.service` so it remains cold-standby and does not compete for SQLite WAL locks.
5. Update Nginx `proxy_pass` from `https://127.0.0.1:8443` to `http://unix:/opt/goldbach-web-compose/active.sock:` and widen the cached logo regex to `^/sponsors/logo/[1-9][0-9]{0,15}(?:-[0-9]{1,16})?\.png$`, then run `sudo nginx -t && sudo systemctl reload nginx`.

## Live Automated Release & Dual-Slot Operations (Post-Cutover)
- **CI-gated automatic release (`goldbach-prod-release.timer`, every 2 minutes)**:
  - Polls `Goldbach-Proofs/goldbach-web` `main` via `git ls-remote` (zero REST API quota when unchanged).
  - When a new commit lands on `main`, verifies GitHub Actions `web/checks` passed on that exact SHA, extracts the tarball into `/opt/goldbach-web-compose/releases/<sha>`, and promotes atomically via `/usr/local/sbin/goldbach-prod-slot.sh deploy <sha>`.
  - Writes release receipts to `/opt/goldbach-web-compose/receipt/prod-release-status.json` and retains the latest 5 releases. When the optional production handoff is installed and its batch is pinned, the new slot can resume the existing writable three-database set after validation.
- **Catalogue & proof-base hot-reload**:
  - `goldbach-catalogue.timer` (`/opt/goldbach-web/publish_catalogue.py`) detects Compose mode and triggers `goldbach-compose-data.service` instead of restarting legacy `goldbach-web.service`; the active container hot-reloads `/content/current` automatically on the next request.
- **Operator commands**:
  ```bash
  # Inspect active slot, SHA, and /health
  sudo /usr/local/sbin/goldbach-prod-slot.sh status

  # Legacy unbound layout only. Never use this shortcut for a bound three-database site.
  sudo /usr/local/sbin/goldbach-prod-slot.sh rollback

  # Resume auto-release after a rollback or failed SHA
  sudo /usr/local/sbin/goldbach-prod-release.py --resume
  ```

## Historical rollback for the unbound legacy layout

Once a three-database writer is bound, skip this entire section. Use the [checkpoint and recovery procedure](../../docs/phase1-recovery.md) to preserve later writes.
- **Preferred dual-slot rollback (health-gated + `hold_sha` protection)**:
  ```bash
  sudo /usr/local/sbin/goldbach-prod-slot.sh rollback
  ```
- **Manual symlink rollback when standby slot is already warm**:
  ```bash
  CUR=$(readlink /opt/goldbach-web-compose/active.sock)
  TARGET=$([ "$CUR" = "blue/site.sock" ] && echo green || echo blue)
  curl --unix-socket "/opt/goldbach-web-compose/$TARGET/site.sock" -fsS http://localhost/health >/dev/null \
    && sudo ln -sfn "$TARGET/site.sock" /opt/goldbach-web-compose/.next \
    && sudo mv -Tf /opt/goldbach-web-compose/.next /opt/goldbach-web-compose/active.sock \
    && echo "Rolled back active.sock -> $TARGET/site.sock"
  ```
  > If the standby slot fails `/health` (or is stale/stopped), do **not** flip `active.sock`; execute the `<10s` legacy fallback below immediately.
- **Full fallback to legacy `goldbach-web.service` (<10s)**:
  ```bash
  sudo /usr/local/sbin/goldbach-rollback-legacy.sh
  ```
