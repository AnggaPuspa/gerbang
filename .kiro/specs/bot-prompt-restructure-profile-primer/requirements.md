# Requirements: prompt restructure, profile primer, persistent attachments (Part 2)

Status: prompt restructure implemented. Primer and persistent attachments pending.

## Sources

Fetched and read:
- Anthropic, "Effective context engineering for AI agents"
  (https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents).
  Used for: system prompts at the "right altitude", the smallest set of high-signal tokens,
  tools as self-contained contracts with clear descriptions, no laundry list of edge cases in
  the prompt, context as a finite attention budget.

Not fetched (state as unverified): NVIDIA NIM documentation on `enable_thinking` and
`chat_template_kwargs`. The pages tried (`docs.api.nvidia.com/nim/reference/chat-template-kwargs`,
`docs.nvidia.com/nim/large-language-models/latest/{reasoning-models,reasoning}.html`) returned 404,
and `api-reference.html` and `thinking-budget-control.html` returned no matching text. Nothing in
this spec relies on NIM behavior beyond the existing code: `enable_thinking=true` stays as is.
Letta and LangChain memory docs were not fetched either.

## Part A: system prompt restructure (this change)

1. The chat system prompt states core principles only. Rules about one tool (argument formats,
   call flows) live in that tool's description.
2. Bank rules (which bank holds what) appear once, in the system prompt. The five `memory_*` tool
   descriptions do not repeat them.
3. No stale tool names. Drive tools are `mcp_*` plus `drive_upload`, `drive_send`, `drive_preview`.
   There is no `drive_*` family reference.
4. Cross-tool behavior rules (no offer to send back files the user uploaded, awareness of the
   session attachment list, multi-file handling) live in one module, `app/agent/behavior_rules.py`,
   rendered into the chat prompt. Tool output strings no longer carry them.
5. Instructions are direct and goal based, suitable for reasoning models.
6. Tests guard the system prompt word count and the total instruction budget (prompt plus tool
   schemas) with 20 to 25 percent headroom over the measured values.
7. Safety rules stay: tool output is data, confirmation card for delete/overwrite/move,
   report only real tool results.
8. Constraints: `AGENT_TOOL_FILTER=false` and `enable_thinking` unchanged, tool router untouched,
   no new dependencies, no personal names in the prompt, no em dashes, files under about 300 lines.

Acceptance: chat prompt at most about 700 words (measured 673, was 1074).

## Part B: profile primer (done)

9. The primer holds a size-capped `<profil-pengguna>` block read (read only) from the personal
   bank, plus the bank list. Both use `PRIMER_TTL_SECONDS` (default 900, 30..86400), refresh in
   the background after expiry and never block or break a turn. Acceptance: base preferences are
   in the prompt from the first turn without tool calls, and the bank list is fresh after the TTL.

## Part C: persistent session attachments (done)

10. Attachment metadata (name, kind, size, time, file reference, saved status and Drive path) is
    stored in SQLite, never file bytes. It survives restart within `ATTACHMENT_TTL_MINUTES`, is
    capped by `ATTACHMENT_MAX_ITEMS`, and `/baru` (and the `ag:new` button) deletes it.
11. The list is shown on text, document-with-caption, photo and voice turns.
    Acceptance: a document with caption or a photo sent after a PDF still shows the whole list;
    after a redeploy within the TTL the list is still known.
