# Design: actionable agent (v2)

- `app/agent/tools.py`: `Tool.risk_fn` (can only raise risk, fails closed) and `Tool.timeout` (slow transfers).
- `app/agent/mcp_client.py`: `McpTool.destructive` from `annotations.destructiveHint`.
- `app/agent/tools_mcp.py`: `classify_risk(name, read_only, destructive)`, `args_risk`, richer `describe`.
- `app/drive/reader.py`: read-only `DriveReader` (resolve, deny rules, `open_for_send`, `close_matches`). `app/drive/send.py`: streamed `send_document`. `app/agent/tools_drive.py`: `drive_send`.
- `app/agent/tools_lms_files.py`: `lms_materi_baru`, `lms_materi_ambil`. Choice list stored in LMS `sync_state` key `agent_choice` (15 min). `LmsSync.client` property added.
- `app/agent/prompts.py`: domain map, proactive rule, ladder, action rules, routine variant.
- Compose: `${DRIVE_HOST_PATH}:/data/drive:ro`; `_materi` mount stays opt-in.

## Contract for gerbang-drive
- Tool annotations: `readOnlyHint` on read tools; `destructiveHint: false` on create/append; `destructiveHint: true` on delete/move/replace.
- Overwrite is a boolean argument named `overwrite` (or `replace`/`force`); default false and the server refuses to overwrite without it.
- Paths are relative to the Drive root.
