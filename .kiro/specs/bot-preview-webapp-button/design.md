# Design: preview Web App button

## Goal

Let the user open Drive files and LMS materials inside Telegram. A request such as "buka Pedoman TA" produces an answer with an inline button. In a private chat the button is a Telegram Web App button that opens the gerbang-drive viewer. "Kirim file-nya ke sini" keeps sending the document.

## Architecture

```
user text -> router (preview intent adds the drive group)
          -> agent loop -> drive_preview(path) / lms_materi_ambil(destination=preview|drive|both)
                             |                                  |
                             +--> PreviewService.request(path) -> MCP create_preview_link
                             |         (gerbang-drive PR #5)
                             +--> ToolContext.preview_buttons  (PreviewButton(label, url))
          -> runner.finish(): AgentResult.buttons (chat mode, no pending)
          -> handlers._deliver: redact text, last chunk gets [preview row] + answer keyboard
```

| Module | Role |
|---|---|
| `app/agent/preview.py` | Extension to type map, labels, HTTPS check, `/p/<token>` redaction, `PreviewButton`, `build_markup`, `PreviewService`, `attach` |
| `app/agent/tools_preview.py` | `drive_preview(path)` tool (group `drive`, READ, 20 s) |
| `app/agent/tools_lms_files.py` | destination `preview`, and a button after `drive` / `both` saves |
| `app/agent/tools.py` | `ToolContext.preview_buttons` (last field, default empty list) |
| `app/agent/runner.py` | `AgentResult.buttons`, set in `finish()` only in chat mode and without a pending action |
| `app/agent/handlers.py` | `_deliver`: redaction, preview row above the answer keyboard, fallbacks |
| `app/agent/tools_mcp.py` | hides the raw `create_preview_link` tool from the model |
| `app/agent/setup.py` | registers `drive_preview`, stores `bot_data["preview"]` when an MCP client exists and `PREVIEW_BUTTON_ENABLED` is true |
| `app/logging_setup.py` | `RedactionFilter` redacts `/p/<token>` even with no secrets configured |

## Decisions

- **The URL never reaches the model.** Tool results say "Tombol Buka PDF sudah disiapkan" and tell the model not to write a URL. The URL lives only in `ToolContext.preview_buttons` and in the Telegram message markup. `PreviewButton` and `PreviewResult` hide the URL in `repr`. `create_preview_link` is excluded from `mcp_*` so the model cannot obtain a raw URL. As a second layer `_deliver` redacts `/p/<token>` in the answer before it is stored in chat history and before it is sent, and the log filter redacts it too.
- **Cheap local checks first.** The extension is checked before any server call, so `.pptx` or `.zip` never cost a request. When `DRIVE_ROOT_DIR` is mounted the bot checks that the file exists and suggests close matches, like `drive_send`.
- **Always degrade.** `PreviewService.request` never raises. It handles an unknown tool (`McpError` or an `isError` text), `McpUnavailable`, `McpAuthError`, timeout, any other exception, non-JSON or non-object answers, `ok != true`, a missing URL and a non-HTTPS URL. Server error text (English) maps to short Indonesian reasons. Logs carry exception type names only. The call uses `retry_on_network=False` so a slow link is not requested twice.
- **Web App only in private chats.** The Bot API documents `web_app` as "Available only in private chats between a user and the bot". `_deliver` uses `message.chat.type == "private"` (a missing attribute counts as private, the bot is single user). Otherwise a `url` button is used. If Telegram answers `BadRequest`, the retry uses url buttons, then plain text with `Buka: <url>`.
- **Routine mode never gets a button.** The tool refuses, `lms_materi_ambil` never attaches in routine mode, and `finish()` only copies buttons in chat mode.
- **Confirmation flow untouched.** `confirmation_html`, `confirm_keyboard` and the pending path are unchanged. Buttons are dropped when an action is pending.
- **Keyboard layout.** The preview row is a separate row above the existing answer keyboard (`kit.markup` only accepts callback and copy buttons, so the preview row is built in `preview.build_markup` and merged). At most 3 preview buttons per answer, deduplicated by URL.
- **Prompt budget.** The chat prompt grew by about 35 words. The existing size guard in `tests/test_agent_prompts.py` moved from 700 to 750 words.

## Adaptations versus the PRD

- `drive_send` already exists, so "kirim file" needs no change. `drive_preview` takes a path that the model finds with `mcp_*` search, because the bot has no file picker of its own.
- `lms_materi_ambil` got a destination `preview` (and a button for `drive` / `both`) instead of a separate tool.
- `lms_materi_ambil` has risk WRITE, not DESTRUCTIVE, so it never shows a confirmation card. The button is therefore attached to the final answer message, not to a card. Cards exist only for DESTRUCTIVE tools and `lms_tugas_kumpul`.
- Preview of a material needs the `_materi` mount. The Drive path sent to the server is `courses/_materi/<matkul>/<file>`.

## Addendum: button after save, delete rule

- `app/agent/preview_auto.py` (`attach_saved`) is called by `drive_upload` (final server path), `note_save` (`notes/...` path) and the MCP wrapper of `write_file` (path argument, only after a non-error result). It reuses `PreviewService` and `preview.attach`, so the URL stays in `ToolContext.preview_buttons`. It is best effort, capped at 4 seconds, silent on any failure, and skipped in routine mode, when the switch is off or when the extension is unsupported.
- The system prompt has an explicit rule that delete/remove requests, including short ones ("gak jadi, hapus aja"), must call `mcp_delete_path(path)` (confirmation card is automatic). The router opens the `drive` group for delete, cancel and move words unless the request is about a routine. The chat prompt word limit went from 750 to 820 for these rules.

## Not verified

- No real Telegram client or gerbang-drive PR #5 was available. Tests use fakes. The server's exact error wording is assumed from the contract, so unknown wording maps to a generic Indonesian message.
- Whether Telegram accepts the production URL host as a Web App (it must be HTTPS and reachable by the client) depends on the deployment.
- Exa search was not available. Sources were read through plain page fetches.

## Sources

- [Bot API: InlineKeyboardButton](https://core.telegram.org/bots/api#inlinekeyboardbutton): `web_app` is "available only in private chats between a user and the bot" and takes a `WebAppInfo`.
- [Telegram Web Apps (Mini Apps)](https://core.telegram.org/bots/webapps): background for opening an HTTPS page inside Telegram.
- [python-telegram-bot: InlineKeyboardButton](https://docs.python-telegram-bot.org/en/stable/telegram.inlinekeyboardbutton.html): `web_app` argument (added in 20.0, docs of v22.8).
- [python-telegram-bot: WebAppInfo](https://docs.python-telegram-bot.org/en/stable/telegram.webappinfo.html): fetched and confirmed, `WebAppInfo(url)` takes an HTTPS URL, added in version 20.0.

## Review decisions

- **Plain-link last resort (intended).** The fallback chain is Web App button, URL button, then a `Buka: <url>` line. The link then stays in Telegram chat history. This is accepted because it only happens when Telegram rejects both button types and the link expires in about 30 minutes.
- **`drive` and `both` add the button (intended).** The PRD requires the button for these destinations when the format is supported. A preview failure there is silent and never fails the save.
- **Reuse rule.** `preview` reuses a saved material only if its size equals the LMS `file_size` (and that is non-zero). Otherwise `_unique_rel` picks a new name and the file is downloaded.
- **Redaction scope.** Logs redact any bare `/p/<token>` (8+ chars). The answer text redacts only full `http(s)://host/p/<token>` URLs with a token of 16+ chars, so links like `https://shop.example/p/product-123` survive.
- **Labels stay type-only** (`Buka PDF`, `Buka Catatan`, ...) as the spec requires. Filenames are not added.
- **Confirmed actions.** After **Ya, lanjut**, a successful `mcp_write_file` keeps its button (the tool wrapper attaches it) and `mcp_move_path` gets one for the destination via `attach_saved` (files only, not folders or deletes). The button is added by editing the result message markup; failures are ignored. The context line stored for the next turn never contains the link.
