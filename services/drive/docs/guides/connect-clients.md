# Connect MCP clients

Example for Kiro (`~/.kiro/settings/mcp.json`, inside `mcpServers`):

```json
"gerbang-drive": {
  "url": "https://drive-mcp.example.com/mcp",
  "headers": { "Authorization": "Bearer ${DRIVE_MCP_TOKEN}" },
  "disabled": false
}
```

The `mcp.json` example above is unchanged. With write mode on, the 5 write tools also appear through the same server. The URL is the example production host. Use your own domain.

The LMS tools (`lms_jadwal`, `lms_tugas`, `lms_cari_materi`, `lms_status`) are also available through the same server. For Kiro to run them without asking for confirmation, add `autoApprove` (all of them are read-only):

```json
"gerbang-drive": {
  "url": "https://drive-mcp.example.com/mcp",
  "headers": { "Authorization": "Bearer ${DRIVE_MCP_TOKEN}" },
  "autoApprove": ["lms_jadwal", "lms_tugas", "lms_cari_materi", "lms_status"],
  "disabled": false
}
```

If the live LMS tools are enabled, they are read-only too (`lms_tugas_detail`, `lms_baca_materi`, `lms_materi_baru`, `lms_pengumuman`, `lms_quiz`, `lms_nilai`). `lms_nilai` returns personal grades, so you may prefer to keep confirmation on for it.

Do not add write tools to `autoApprove`. See [Write tools](../reference/write-tools.md) and the [MCP tools reference](../reference/mcp-tools.md).

Back to the [documentation index](../README.md).
