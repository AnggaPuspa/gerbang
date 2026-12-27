# Enable write mode

The root `docker-compose.yml` mounts the `drive-data` volume at `/drive` read-write (the container path is literal because Coolify rejects variables there). `DRIVE_MOUNT_MODE` does not apply to it. The only write switch is `DRIVE_WRITE_ENABLED` (default `false`, the write tools are not registered). So while it is `false`, write protection is in the application layer, not in the mount. The folder must belong to uid 1000, which is true for the named volume. `docker-compose.local.yml` still uses `DRIVE_MOUNT_MODE` (default `ro`).

What the write tools do is described in [Write tools](../reference/write-tools.md).

## Steps

1. If you replaced the volume with your own host folder (see [Deploy the drive service](deploy.md#the-folder)), make sure uid 1000 owns it:

   ```bash
   sudo chown -R 1000:1000 /srv/my-notes   # if not already
   ```

2. Add `DRIVE_WRITE_ENABLED=true` to `.env` (optional: `DRIVE_WRITE_MAX_MB`, `DRIVE_PROTECTED_PATHS`, `DRIVE_WRITE_EXTENSIONS`, `DRIVE_UPLOAD_MAX_MB`, `DRIVE_UPLOAD_EXTENSIONS`). The compose file passes all of them.
3. Apply it: `docker compose --profile drive up -d`, then check the log: `Drive MCP ready: ... write_enabled=True`, and `tools/list` contains 16 tools.
4. Try it in a test folder: `create_folder("_uji")`, `write_file("_uji/a.md", "x")`, `delete_path("_uji/a.md")`, `delete_path("_uji")`.
5. Upload smoke test (must return 201, then 401 without a token), then clean up with `delete_path`:

   ```bash
   printf 'hello' > test.txt
   curl -s -w "
%{http_code}
" -X PUT --data-binary @test.txt -H "Authorization: Bearer $TOKEN" \
     "http://localhost:8001/upload?path=_test/test.txt"                      # 201
   curl -s -o /dev/null -w "%{http_code}
" -X PUT --data-binary @test.txt \
     "http://localhost:8001/upload?path=_test/test.txt"                      # 401
   # clean up: delete_path("_test/test.txt") then delete_path("_test")
   ```

## Turn write mode off

Remove `DRIVE_WRITE_ENABLED` (or set it to `false`) and run `docker compose --profile drive up -d`. For a hard read-only mount, use a compose override file that mounts your folder with `:ro` (see [Deploy the drive service](deploy.md#volumes)).

## Operational notes

`delete_path` is permanent (there is no trash), so consider a backup or snapshot of the Drive on the VPS. Clients such as Kiro should NOT put the write tools in `autoApprove`.

Back to the [documentation index](../README.md).
