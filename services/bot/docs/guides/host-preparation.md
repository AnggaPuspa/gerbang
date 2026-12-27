# Host preparation

Host paths contain a Coolify service UUID, written `<service-uuid>` here. Replace it with the folder name of your Coolify service.

Run these on the VPS before the first deploy.

## 1. Make sure `notes/` exists

The bot mounts only this folder, writable. Create it if missing:

```bash
mkdir -p /data/coolify/services/<service-uuid>/data/notes
```

The container runs as uid/gid 1000, so that user must be able to write there. If captures fail with `⚠️ Gagal menyimpan catatan`, check ownership and permissions of this folder (for example `chown -R 1000:1000` on `notes` if your FileBrowser setup allows it).

## 2. Create the state folder

The bot keeps its SQLite database in `./state` (mounted at `/state`). It must be owned by uid/gid 1000:

```bash
mkdir -p ./state
chown -R 1000:1000 ./state
```

## 3. Locate gerbang-drive's `bridge.db`

The bot reads `bridge.db` read-only to monitor ingest. Its location depends on where the gerbang-drive Compose project keeps its `state/` folder. Find it with:

```bash
find / -name bridge.db -path "*state*" 2>/dev/null
# or, from the running container:
docker inspect <drive-mcp-container> --format '{{ range .Mounts }}{{ .Source }} -> {{ .Destination }}{{ println }}{{ end }}'
```

Compose appends `/bridge.db` to `DRIVE_MCP_STATE_HOST_PATH`, so set the variable to the **directory** that contains the file. For example, if the file is `/srv/drive-mcp/state/bridge.db`:

```env
DRIVE_MCP_STATE_HOST_PATH=/srv/drive-mcp/state
```

The default is `/data/drive-mcp/state`. If the path is wrong, the monitor reports `bridge.db` as unreadable instead of crashing.

## 4. Check container names for `DRIVE_MCP_HEALTH_URL`

The bot joins the Hindsight network and the `coolify` network, so it reaches other containers by container name. List them:

```bash
docker ps --format '{{.Names}}'
```

Find the gerbang-drive container (Coolify often adds a random suffix to the name) and set:

```env
DRIVE_MCP_HEALTH_URL=http://<drive-mcp-container-name>:8000/health
```

Do the same for `HINDSIGHT_API_BASE_URL` if your Hindsight container name differs from the default. You can also use `https://mcp.example.com`.

## 5. Prepare the LMS folders (only when LMS is enabled)

```bash
mkdir -p /data/coolify/services/<service-uuid>/data/courses/_lms
chown 1000:1000 /data/coolify/services/<service-uuid>/data/courses/_lms
# only if LMS_MATERI_DOWNLOAD_ENABLED=true
mkdir -p /data/coolify/services/<service-uuid>/data/courses/_materi
chown 1000:1000 /data/coolify/services/<service-uuid>/data/courses/_materi
```

If you use other host paths, set `LMS_DOCS_HOST_PATH` and `LMS_MATERI_HOST_PATH`. Docker creates a missing mount source as root, which the bot (uid 1000) cannot write, so always create and `chown` them first.
