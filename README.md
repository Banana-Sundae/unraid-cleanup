# Unraid Tools

A small web app, protected by a login, for freeing space on an Unraid server and keeping Plex's database healthy.

| Tab | What it does | How it deletes |
|---|---|---|
| **Old torrents** | Lists items in your torrent folders (e.g. a downloads folder and a cross-seed folder) whose *newest* file is older than N days (default 14), biggest first | You pick, it confirms, then deletes (or moves to trash) |
| **Duplicates** | TV: the same `SxxEyy` twice in one show. Movies: more than one video file in one movie folder. Optional HD↔4K cross-library mode | You pick, it confirms, then deletes (or moves to trash) |
| **Large shows/movies** | The biggest shows and movies across all libraries (default over 50 GB), with HD and 4K versions grouped into one expandable row. Each version is matched to the Sonarr or Radarr instance that manages it, 4K instances included | **Only through Sonarr/Radarr**: delete a series or movie, or one season's files (unmonitoring it). Search box to filter by name. When deleting, if the same show/movie is also in another instance (e.g. a synced 4K one), you're offered an optional checkbox to delete it there too. When deleting a 4K version, the copy that stays can be switched from its 4K profile (e.g. Ultra-HD) to a 1080p one: pick the profile per instance in **Settings → Connections**, and confirm or change it in the delete dialog. **Explore** opens any folder in the disk usage browser |
| **Disk usage** | A built-in browser: scan a folder once, then click through it. Sort by any column, filter by size / % / file count / folders vs files, and search names | Select items (select-all covers only what's shown) and delete them after a confirmation that lists every path and size; anything not going to the trash needs an explicit "permanently deleted" tick |
| **Plex database** | Stops your Plex container, backs up its database, runs an integrity check, and on request repairs it or restores an older backup (Plex's own dated ones or the app's), then starts Plex again. Same steps as [ChuckPa's PlexDBRepair](https://github.com/ChuckPa/PlexDBRepair) | Never deletes. A repaired database only replaces the original after it passes the integrity check, and a backup is always taken first |

### Server tools (read only)

| Tab | What it shows |
|---|---|
| **Server health** | Array state, last parity check, every disk's status, temperature, errors and free space, and pool usage. Read from Unraid's own status files, so sleeping disks are not spun up |
| **App databases** | Every SQLite database in appdata (autobrr, Sonarr, Radarr, Plex and so on), biggest first, with growth over the last week, free space inside the file, its biggest tables, an integrity check and tips for shrinking it. Opened read-only; nothing is changed |
| **Cache and mover** | What fills each pool, share by share, and what the mover will do with it on its next run. Flags files sitting on a pool that the mover will leave there |
| **Alerts** | Scheduled checks (every 6 hours by default) for a stopped array, disabled disks, disk errors and temperature, parity errors, full pools and big or fast-growing databases. One notification per new problem, to ntfy, a Discord webhook or any JSON webhook. Set up in **Settings → Server tools** |

These need two optional read-only paths in the container template, **Unraid /mnt** (`/mnt` → `/host/mnt`) and
**Unraid status** (`/var/local/emhttp` → `/host/emhttp`). Without them the tabs say what's missing. Unraid keeps its own saved copy of the template, so on an existing container add both paths by hand: **Docker** tab → the container → **Edit** → **Add another Path**, Access Mode **Read Only**. Unraid's status
files are internal to Unraid, so a future Unraid update could change what they hold.

Nothing is deleted without a confirm dialog. Every deletion is written to `/config/deletions.log`.

---

## Install on Unraid

GitHub builds the image automatically on every push to `main` and publishes it to
`ghcr.io/banana-sundae/unraid-tools:latest`.

### Option A: Unraid template (recommended)

1. Open an Unraid terminal (the `>_` icon top right) and run:
   ```bash
   wget -O /boot/config/plugins/dockerMan/templates-user/my-unraid-tools.xml https://raw.githubusercontent.com/Banana-Sundae/unraid-tools/main/unraid/unraid-tools.xml
   ```
2. **Docker** tab → **Add Container** → **Template** dropdown → pick **unraid-tools** under *User templates*.
3. Check the three fields, then click **Apply**:
   * **Web UI port**: `8080` (change it if something else uses 8080)
   * **Appdata**: `/mnt/user/appdata/unraid-tools`
   * **Data share**: the share holding your media and downloads, e.g. `/mnt/user/media`. Inside the app it appears as `/data`
   * **Docker socket** (optional, for the Plex database tab): `/var/run/docker.sock`. Leave it empty if you don't use that tab. See [Plex database](#plex-database) for what this access means
4. Click the container icon → **WebUI**. You'll be sent to **Create account** (first start only).
5. Work through **Settings** in the sidebar (see [Settings](#settings) below).

Updates: the Docker tab shows "update ready" when a new image is published. Click it, or use **Check for Updates**.

### Option B: docker compose (Compose Manager plugin, or the CLI)

Use [`docker-compose.yml`](docker-compose.yml) as-is:
```bash
docker compose up -d
```

### Option C: build on the server from source
```bash
git clone https://github.com/Banana-Sundae/unraid-tools.git && cd unraid-tools && docker build -t unraid-tools .
```
Then follow Option A, but set **Repository** to `unraid-tools`.

### Moving from unraid-cleanup

The app used to be called **unraid-cleanup**. The old image name is still published for now, so an old container keeps
updating, but switch when you can. Editing the container keeps all its paths and settings (Docker socket, `/host/mnt`,
`/host/emhttp`, Data share), because Unraid edits its own saved copy of the template:

1. **Docker** tab → click the **unraid-cleanup** icon → **Edit**.
2. Change **Name** to `unraid-tools` and **Repository** to `ghcr.io/banana-sundae/unraid-tools:latest`.
   Optionally set **Icon URL** (shown with **Advanced View**) to
   `https://raw.githubusercontent.com/Banana-Sundae/unraid-tools/main/unraid/icon.png`.
3. Leave **Appdata** as it is (`/mnt/user/appdata/unraid-cleanup`). The folder name doesn't matter, and your login,
   settings and deletion log stay where they are.
4. Click **Apply**. Unraid pulls the new image and recreates the container under the new name.

Plex database backups made under the old name stay in `unraid-cleanup-backups` and are still listed and restorable.

---

## Login

* On first start every page redirects to **Create account**. The username and password you choose are stored in `/config/auth.json` (in the Appdata folder). The password is hashed with scrypt and a random salt and never stored in plain text. The file is `chmod 600`.
* Sessions last 7 days, in an HttpOnly, SameSite=Strict cookie.
* After 5 failed logins from one IP within 5 minutes, that IP must wait.
* **Settings → Security** changes the username/password. This signs out every other device.
* **Forgot the password?** Delete `/mnt/user/appdata/unraid-tools/auth.json` and reload the page. You'll be asked to create an account again. Your settings are kept.
* There is no terminal in the app: everything is plain web pages and JSON calls behind the login.
* Until you create the account, anyone who can reach the port could create it. Do the setup right after the first start. Don't expose this app to the internet; use a VPN (e.g. WireGuard or Tailscale) for remote access.

---

## Settings

Everything is set from **Settings** in the sidebar. Nothing about your server is built into the app: a new install starts with no folders, and everything you choose is stored only in `/config/settings.json` in your appdata folder.

| Page | What's there |
|---|---|
| **Media libraries** | TV and movie library folders (picked with a folder browser), and which file extensions count as video |
| **Torrents** | One or more torrent folders (e.g. a downloads folder and a cross-seed folder), how many days before items count as old, names to always skip |
| **Cleanup rules** | Trash folder on/off, large shows/movies size threshold, where disk usage scans start |
| **Connections** | Sonarr and Radarr instances. Add as many as you like, e.g. a separate 4K Sonarr |
| **Security** | Change the username/password |
| **Advanced** | All settings as raw JSON |

The first three pages share a **Save changes** button at the top. If you try to leave with unsaved edits, the app asks first. Connections save as soon as you click **Save** in their dialog.

### Adding Sonarr / Radarr

1. **Settings → Connections → Add Sonarr**.
2. Enter a name, the URL as this container can reach it (e.g. `http://<unraid-ip>:8989`) and the API key (Sonarr → Settings → General → Security). Turn on **4K instance** if it's your 4K Sonarr.
3. Click **Test**. The app connects, reads Sonarr's root folders, and adds a **path mapping** for each one with a suggested local folder (highlighted). Check each suggestion, or pick the right folder with **Browse…**, then **Save**.
4. Repeat for a 4K instance and for Radarr.

A path mapping links how a folder looks in Sonarr's container (*remote*, e.g. `/tv`) to how it looks here (*local*, e.g. `/data/media/tv`). Without the right mapping, shows appear as "not in Sonarr".
If a show doesn't match through the mappings, the app falls back to matching the folder name. It only does that when no other instance's mappings cover the folder, so a 4K copy can never be matched to (and deleted from) the HD Sonarr.

API keys are stored in `settings.json` (`chmod 600`) and are never sent back to the browser in full. The pages only show the last 4 characters.

### Sonarr / Radarr API calls used (v3 API: Sonarr v3/v4, Radarr v3+)

| Action | Calls |
|---|---|
| Match folders | `GET /api/v3/series` |
| Mark tracked duplicate | `GET /api/v3/episodefile?seriesId=` |
| Delete series | `DELETE /api/v3/series/{id}?deleteFiles=true&addImportListExclusion=…` |
| Delete a season | `PUT /api/v3/series/{id}` (season unmonitored) → `PUT /api/v3/episode/monitor` → `DELETE /api/v3/episodefile/bulk` |
| Match movie folders / tracked movie file | Radarr `GET /api/v3/movie` |
| Delete movie | Radarr `DELETE /api/v3/movie/{id}?deleteFiles=true&addImportExclusion=…` |
| Read quality profiles / switch a profile | `GET /api/v3/qualityprofile` · `PUT /api/v3/series/{id}` (Radarr `/movie/{id}`) with the new `qualityProfileId` |
| Find the same show/movie in other instances | `GET /api/v3/series/{id}` → `GET /api/v3/series` on each other instance, matched on TVDB id (Radarr: `/movie`, TMDB id) |
| Rescan after deleting a duplicate | Sonarr `POST /api/v3/command` `RescanSeries` · Radarr `POST /api/v3/command` `RescanMovie` |
| Unmonitor a duplicate | Sonarr `PUT /api/v3/episode/monitor` (that episode) · Radarr `PUT /api/v3/movie/editor` |

---

## Testing it safely

**1. Automated tests (any machine with Python 3.12+):**
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest && .venv/bin/pytest -q
```
These build a fake library with sparse files, run a fake Sonarr/Radarr, and exercise setup/login, every scan, deletes, path guards and the Sonarr calls. GitHub Actions runs them before building each image.

**2. On Unraid, before deleting anything real:**
1. In **Settings → Cleanup rules**, turn on **Move files to a trash folder** and click **Save changes**. Deletes now *move* files there instead, and the banner at the top confirms it.
2. Run each scan and sanity-check the lists. Scans only read files.
3. Delete one small item from each tab. Check it appears under `.cleanup-trash/<date>/…` and in `/mnt/user/appdata/unraid-tools/deletions.log`.
4. For Sonarr, pick a show you don't mind losing. Try **Delete season files…** first, then check Sonarr shows the season unmonitored with no files.
5. When you're happy, empty the trash folder yourself. You can also turn the trash folder off to delete permanently.

---

## Things worth knowing

* **Hardlinks.** If torrents are hardlinked into your library (the TRaSH-guides layout), deleting the torrent copy frees nothing until the library copy goes too. The torrent tab's **Frees** column accounts for this, and both tabs mark hardlinked files.
* **Torrent clients.** This removes files, not torrents. Anything still loaded in your client will show "missing files". Use the client's seeding limits to remove torrents, or remove them there first. Don't add a folder that only holds `.torrent` files.
* **Cross-seeds.** If a cross-seed is hardlinked to a download, deleting only one of them frees nothing. The **Frees** figure counts that space only when both are selected.
* **Duplicates.** Sonarr and Radarr only track one file per episode or movie. The `untracked` copy is the stray. **Auto-select: untracked only** picks just those. When deleting, you can have the app **rescan** the series/movie in Sonarr/Radarr (so it picks up the remaining copy if you deleted the one it tracked) and **unmonitor** the episode/movie so another copy isn't downloaded. Each duplicate group also has its own **Unmonitor** button.

## Plex database

The **Plex database** tab needs the Docker socket (`/var/run/docker.sock`) mounted into this container, so it can stop
and start Plex. **That gives this app full control over every container on the server**, so keep its login strong.
Leave the socket out if you don't want the tab; everything else works without it.

How it works:
1. Pick your Plex container in the tab. Its appdata folder is found from Docker; no paths to enter.
2. **Check database** stops Plex, copies the database files (`com.plexapp.plugins.library.db`, the blobs database and their `-wal`/`-shm` files) into
   `unraid-cleanup-backups/<date>` next to the database, runs `PRAGMA integrity_check`, and starts Plex again.
3. **Repair database…** does the same backup and check, then for each database: exports everything, imports it into a new file,
   checks the new file, reindexes it, and only when every database rebuilt cleanly swaps them in. If anything fails the
   originals are left as they were.

The SQLite commands run in a temporary container made from your Plex image, using **Plex SQLite** (a stock `sqlite3` can
damage Plex's database), with only the Plex appdata mounted and no network. Plex is only started again if it was running before.
4. **Restore a backup** lists the dated copies Plex makes itself (`com.plexapp.plugins.library.db-YYYY-MM-DD`, from its
   scheduled *Backup database* task) and the app's own backups, all from the `Databases` folder in Plex's appdata. Listing
   doesn't stop Plex. **Restore…** stops Plex, backs up the current database, checks the chosen backup's integrity, swaps
   it in only if it's healthy, and starts Plex again. Like PlexDBRepair's restore, anything added since that backup is lost.

Backups are never removed by the app; delete old ones from the Plex appdata folder yourself.

## Environment variables

| Var | Default | |
|---|---|---|
| `WEB_PORT` | 8080 | UI port inside the container |
| `DATA_ROOT` | `/data` | the folder picker and disk usage can't go outside this folder (`NCDU_ROOT` from older versions still works) |
| `CONFIG_DIR` | `/config` | settings.json, auth.json, deletions.log, alerts.json, db_history.json |
| `HOST_MNT` | `/host/mnt` | where Unraid's `/mnt` is mounted (server tools) |
| `HOST_EMHTTP` | `/host/emhttp` | where Unraid's `/var/local/emhttp` is mounted (server tools) |
| `APPDATA_ROOT` | `$HOST_MNT/user/appdata` | appdata folder for App databases (Settings → Server tools overrides it) |
| `DISABLE_SCHEDULER` | unset | `1` turns off scheduled alert checks |
| `DOCKER_SOCK` | `/var/run/docker.sock` | where the Plex database tab finds Docker |
