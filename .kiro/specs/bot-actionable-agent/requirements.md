# Requirements: actionable agent (v2, bot scope)

Drive write/organise tools live in the gerbang-drive repo. This bot only adds:

1. Proactive behavior: the system prompt maps domains (Second Brain = memory_*, Drive = mcp_* + drive_send, LMS = lms_*), tells the agent to search before asking, and gives a search ladder (`memory_overview` for bank summaries).
2. `drive_send(path)`: send an existing Drive file to Telegram through a read-only mount, streamed, with path containment, no symlinks, deny rules and a size cap.
3. `lms_materi_baru` and `lms_materi_ambil`: list new LMS materials and download one on request to `_materi/<matkul>/` and/or Telegram; numbered choice list on ambiguity; type allowlist; size cap; no overwrite; routine cap.
4. Safe confirmation for MCP write tools: WRITE (no confirm) only when `destructiveHint` is explicitly false, the name has no delete/move/rename/replace/overwrite word and the call does not set overwrite/replace/force/recursive; everything else asks Batal / Ya, lanjut. Destructive calls are refused in routine mode. The confirmation text shows path arguments and only the length of content.
5. Limits: RAM stays under 150 MiB (streaming only), no new dependency or container.
