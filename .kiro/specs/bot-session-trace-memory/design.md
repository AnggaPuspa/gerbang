# Design: session trace memory

## Modules
- `app/agent/trace.py`: pure functions. `build_lines(records, pending, cut)` turns `ToolRecord`
  items (now carrying the raw call arguments) into lines like
  `- drive_upload berhasil path=Laporan/a.pdf`. `format_block` adds the `Jejak aksi:` marker.
- `app/agent/trace_store.py`: best-effort writers into the chat context for failed turns,
  pending cards, Setuju and Batal.
- `app/agent/context.py`: `assistant_row(answer, actions)` shortens only the answer (head and
  tail, 1500 chars) and appends the trace untouched. `append` and `append_user` accept `actions`.
- `app/agent/runner.py`: `AgentResult.actions` is filled in `finish`. `run` wraps `_run` and, for any
  exception except cancellation, attaches `completed_actions` and `trace_lines`.
- `app/agent/handlers.py`: `_deliver` stores the trace with the answer, or the waiting row for a
  card. `_run_agent` stores it for AgentUnavailable, AgentTimeout and any other exception.
  `_confirm_no` records the cancellation.
- `app/agent/outcomes.py` keeps only the short user-facing note (`AGENT_ACTION_NOTE`).

## Decisions
- One assistant row per turn: the trace sits after the answer, so the 40-row cap and the 8-pair
  window cannot drop it apart from its answer, and no extra roles are needed.
- References are read from tool results only for drive_upload and notes (saved path),
  lms_tugas_cek (plan id) and search-like tools (top 3 `path` values). Other tools use call arguments.
  Unknown tools get name and status.
- The guard-fallback turn stores the user row plus a trace-only row, never the replaced answer.
- Rows with `Jejak aksi:` never contain the guard note text, so `strip_guard_notes` leaves them alone.
- Photo and voice turns share `_run_agent` and `_deliver`, so they persist traces the same way.

## Sources actually fetched
- Anthropic, [Effective context engineering for AI agents](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents):
  lightweight identifiers (file paths) as references, structured note-taking, tool result clearing.
- Manus, [Context Engineering for AI Agents](https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus):
  restorable compression (keep the path), keep failed actions in context.
- LangChain and Letta memory docs were not fetched; no claims are taken from them.
