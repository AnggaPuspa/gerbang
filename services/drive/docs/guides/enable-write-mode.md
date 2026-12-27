# Enable write mode

The production `docker-compose.yml` (Coolify) mounts `/drive` with a literal `:rw`, because Coolify rejects variables in the container path of a volume definition. `DRIVE_MOUNT_MODE` does not apply to this file. The only write switch is `DRIVE_WRITE_ENABLED` (default `false`, the write tools are not registered). So while it is `false`, write protection is in the application layer, not in the mount. The host folder must belong to uid 1000. `docker-compose.local.yml` still uses `DRIVE_MOUNT_MODE` (default `ro`) because Coolify does not use it.

What the write tools do is described in [Write tools](../reference/write-tools.md).

## Steps on Coolify

1. Make sure the Drive folder (`/data/coolify/services/<service-uuid>/data`, where `<service-uuid>` is the Coolify service UUID of your FileBrowser data folder) is writable by uid 1000, the same as FileBrowser:

   ```bash
   sudo chown -R 1000:1000 /data/coolify/services/<service-uuid>/data   # if not already
   ```

2. Add the environment variable `DRIVE_WRITE_ENABLED=true` (optional: `DRIVE_WRITE_MAX_MB`, `DRIVE_PROTECTED_PATHS`, `DRIVE_WRITE_EXTENSIONS`, `DRIVE_UPLOAD_MAX_MB`, `DRIVE_UPLOAD_EXTENSIONS`).

   > [!WARNING]
   > The stock `docker-compose.yml` does not pass `DRIVE_UPLOAD_MAX_MB` and `DRIVE_UPLOAD_EXTENSIONS` to the container, so setting them in Coolify has no effect until you add them to the `environment:` block. See [Compose pass-through](../reference/configuration.md#compose-pass-through).

3. Redeploy, then check the log: `Drive MCP ready: ... write_enabled=True`, and `tools/list` contains 16 tools.
4. Try it in a test folder: `create_folder("_uji")`, `write_file("_uji/a.md", "x")`, `delete_path("_uji/a.md")`, `delete_path("_uji")`.
5. Upload smoke test (must return 201, then 401 without a token), then clean up with `delete_path`:

   ```bash
   printf 'halo' > uji.txt
   curl -s -w "\n%{http_code}\n" -X PUT --data-binary @uji.txt -H "Authorization: Bearer $TOKEN" \
     "https://drive-mcp.example.com/upload?path=_uji/uji.txt"                      # 201
   curl -s -o /dev/null -w "%{http_code}\n" -X PUT --data-binary @uji.txt \
     "https://drive-mcp.example.com/upload?path=_uji/uji.txt"                      # 401
   # clean up: delete_path("_uji/uji.txt") then delete_path("_uji")
   ```

## Turn write mode off

Remove `DRIVE_WRITE_ENABLED` (or set it to `false`) and redeploy. For a hard read-only mount, change `:rw` to `:ro` on the `/drive` volume line in `docker-compose.yml` (variables cannot be used there).

## Operational notes

`delete_path` is permanent (there is no trash), so consider a backup or snapshot of the Drive on the VPS. Clients such as Kiro should NOT put the write tools in `autoApprove`.

Back to the [documentation index](../README.md).
