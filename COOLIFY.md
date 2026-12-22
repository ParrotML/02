# Deploy ParrotML/02 on Coolify

Use the **Dockerfile build pack** for a single application. The Compose file is a separate local alternative. No PC connection, SSH session, trading keys, or external database is required. Coolify labels can vary by version.

## First deployment

1. Review and merge the application into `main`. In the destination project select **New Resource → Application → GitHub App** and choose the connected private repository `ParrotML/02` and branch `main`.
2. Select **Dockerfile**. Set Base Directory to `/`, Dockerfile Location to `/Dockerfile`, and Ports Exposes to `8000`. Leave the image startup command in place. Keep one replica and one worker. Disable overlapping or rolling replicas against this volume.
3. Set the runtime environment. Choose `APP_ENV=production`, `DATA_DIR=/app/data`, and a long, unique random `DASHBOARD_PASSWORD` from a password manager. Use at least 16 characters. Keep the password out of Git, build arguments, domain URLs and logs. The sample value is deliberately rejected.
4. Add persistent storage with a named Docker volume mounted at **/app/data**. Save it before deploying. The image creates this directory for UID and GID 10001. An existing volume or bind directory must already allow this user to create and modify files. Do not mount over `/app`. The config, SQLite database, lock, WAL and SHM belong on the same local volume.
5. Point the domain at the VPS and configure its HTTPS URL in Coolify. Enable TLS and HTTP redirection. Preserve the public Host header and WebSocket upgrade through the proxy. Avoid exposing the container port directly on the internet. Set the health check to HTTP GET `/healthz` on port 8000. The Dockerfile already provides a liveness check.
6. Start with a budget of one CPU and about 768 MiB memory on a shared server. Monitor actual usage, free disk and CPU throttling. Configure Docker or platform log rotation, for example three 10 MB files. Use a restart policy such as unless-stopped and allow at least 30 seconds for graceful shutdown.
7. Deploy. Check the build output for pinned dependency installation. Runtime logs should show application startup complete. A permissions error means the volume path or ownership needs attention. A lock error means another process already owns that data directory.
8. Visit the HTTPS domain. Sign in and open **Data feeds**. Confirm BTC metadata, fresh HL book, mark, oracle, OI, candles, public trade channels on all five venues, and FX status. Check the browser's authenticated `/readyz` response. Verify the paper wallet and leave automation disabled until coverage and assumptions have been reviewed.

The chart can fill before the scoring windows. Expect at least one full day of continuous observation for the 24h features. A green liveness check alone cannot establish exchange access. An unreachable venue will retry with backoff. Public data access can vary with regional restrictions. Check outbound HTTPS/WSS including Binance spot 9443 and OKX 8443. From a Coolify terminal, `python -m app.smoke 90` runs a bounded independent public probe. It does not access the production wallet or database. Avoid repeated probes that compete for the same rate budget.

## Back up and verify

Pause new paper entries. If possible close all virtual lots before maintenance. Check free space first. For an online snapshot use Python's SQLite backup API in the application terminal. Avoid concurrent settings edits.

```sh
python - <<'PY'
import datetime, os, pathlib, shutil, sqlite3
root = pathlib.Path(os.environ['DATA_DIR'])
target = root / ('backup-' + datetime.datetime.now(datetime.UTC).strftime('%Y%m%dT%H%M%SZ'))
target.mkdir()
src = sqlite3.connect(root / 'market.sqlite')
dst = sqlite3.connect(target / 'market.sqlite')
src.backup(dst, pages=256)
assert dst.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
dst.close()
src.close()
shutil.copy2(root / 'config.json', target / 'config.json')
print(target)
PY
```

Copy the snapshot folder to protected off-host backup storage using the server's backup facility. Apply retention limits after verifying the copy. A backup on the same volume cannot survive volume loss. For an offline backup, stop the app and snapshot the whole volume with its WAL and SHM. Copying only a live main SQLite file risks losing committed records.

## Restart, update or roll back

- Record the image or commit and back up the data before each update. Use a stop-then-start deployment. Keep the same persistent mount across redeploys. Never run two writers to achieve zero downtime.
- Check `/healthz`, log in again, verify the saved settings, session, balances, open lots and activity, and inspect `/readyz`. Compare equity only after fresh market prices arrive. The simulator does not assume fills during downtime. Missing historical oracle observations can leave funding unresolved. Review alerts and leave entries paused until reconciled or explicitly reset the paper session.
- If a release fails, stop it and select the prior deployment or commit in Coolify. Reuse the volume only with a compatible schema. For an incompatible upgrade restore the matching backup into a **fresh** volume, with the same ownership and no old WAL or SHM files. Mount it at `/app/data`, start one instance and repeat the checks. Keep the failed volume for investigation.
- If login breaks, check HTTPS and forwarded Host, then rotate the dashboard password through runtime environment settings and redeploy. Do not enable development mode on a public domain.

[Coolify Dockerfile reference](https://coolify.io/docs/applications/builds/dockerfile) · [Persistent storage](https://coolify.io/docs/applications/configuration/persistent-storage)
