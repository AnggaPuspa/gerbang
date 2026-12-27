# Backup and restore

All state lives in Docker named volumes. The compose project is named `gerbang`, so volumes are called `gerbang_<name>`. Confirm with `docker volume ls`.

| Volume | Holds | Lose it and you lose |
|---|---|---|
| `gerbang_hindsight-data` | Embedded Postgres of Hindsight | All memories. This is the most important one. |
| `gerbang_drive-data` | Your notes, courses and files | Your files (notes, LMS documents, uploads) |
| `gerbang_gateway-state` | OAuth clients, tokens, sessions (SQLite) | Clients must sign in again. Not critical. |
| `gerbang_drive-state` | Ingest bookkeeping (`bridge.db`) | Files are ingested again. Not critical. |
| `gerbang_bot-state` | Bot settings, routines, LMS sync state | Routines and counters |

Also keep `.env` somewhere safe (a password manager). It holds the keys that tie the volumes together.

## Back up

Stop the writers first so the files are consistent. Then archive each volume with a throwaway container:

```bash
mkdir -p backup
docker compose stop
for v in hindsight-data drive-data gateway-state drive-state bot-state; do
  docker run --rm -v gerbang_$v:/data:ro -v "$PWD/backup":/backup alpine \
    tar czf /backup/$v-$(date +%F).tar.gz -C /data .
done
docker compose up -d
```

A missing volume (for example `bot-state` when you never used the bot) makes Docker create an empty one. Delete it afterwards or ignore the empty archive.

Hindsight can also be backed up with its own tools while running. See the [Hindsight documentation](https://hindsight.ai/oss) for `pg_dump` against its database. The volume copy above is the simple option.

## Restore

```bash
docker compose down
docker volume create gerbang_hindsight-data
docker run --rm -v gerbang_hindsight-data:/data -v "$PWD/backup":/backup alpine \
  sh -c "cd /data && tar xzf /backup/hindsight-data-YYYY-MM-DD.tar.gz && chown -R 1000:1000 /data"
# repeat for the other volumes you want back
docker compose up -d
```

Restore into the same Hindsight version (`HINDSIGHT_VERSION`) that wrote the backup. After a restore, run `docker compose logs hindsight` and check `/health`.

## Notes

- These commands were not run against a live deployment during development (no Docker daemon). Test a restore on a spare machine before you depend on it.
- On Coolify, use its persistent storage backup feature or run the same commands on the host.
- `docker compose down -v` deletes all volumes.
