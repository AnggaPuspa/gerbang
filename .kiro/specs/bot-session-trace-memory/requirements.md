# Requirements: session trace memory

## Problem
The chat context keeps plain user and assistant text. When a turn ran tools, the answer
often omits what they did (for example the Drive path), so the next turn ("pakai file tadi")
cannot refer to it. Confirmation cards, Setuju and Batal left nothing in history, and a
general exception after a successful write left no record.

## Requirements
1. Every turn that runs tools stores a deterministic trace in the assistant row: tool name,
   reference (path, from->to, plan id, task, bank, top 3 search paths) and status
   (`berhasil`, `gagal`, `menunggu_konfirmasi`, `dibatalkan`, `diputus`).
2. The trace comes only from tool names, call arguments and tool results. No raw tool output,
   no URLs or preview tokens, no file contents, at most 8 lines of 160 characters.
3. A confirmation card keeps the original request and a waiting status in history. Setuju
   records the outcome. Batal records that the action was cancelled and not run.
4. Any exception after tools ran (model unavailable, timeout, general error) stores the
   request and the trace. The user still gets the existing friendly error.
5. A turn is stored once. Routine mode is unchanged (it uses no history).
6. Logs never contain keys, message bodies, file contents or paths.

## Acceptance
- (a) Save to Drive on turn 1; the final answer omits the path; turn 2 sees the path.
- (b) Card, Batal, "ganti file-nya aja": history has the request, the waiting row and the cancellation.
- (c) A general exception after a successful write persists the successful trace.

## Out of scope
Expired cards are not recorded (the pending row is already gone, so the tool is unknown).
