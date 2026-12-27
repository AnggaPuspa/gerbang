# LMS (Moodle) integration

Optional and **off by default**. When on, Gerbang reads your own courses, schedule, assignments, materials, announcements and quizzes from a Moodle site through the Moodle web service. It never changes anything in Moodle, except one separate opt-in: submitting an assignment from the bot (`LMS_SUBMIT_ENABLED`, off by default).

Whether this works for you depends on your Moodle administrator. Many sites disable the mobile web service or restrict which functions a token may call. Test with the probe script below before you rely on it.

## What you need

- The base URL of your Moodle site, `https` only, no path: `LMS_BASE_URL=https://moodle.example.edu`.
- A web-service token for your own account (`LMS_WS_TOKEN`). It is a secret with the same power as your read access in the Moodle app.

## Get a token (mobile service)

Moodle issues tokens for the "Moodle mobile web service" (`moodle_mobile_app`). Ask your administrator whether it is enabled. Then use one of these:

- **Username and password sites.** Request a token once from a shell on a machine you trust (the password is typed into your shell history unless you take care, so prefer the browser or the app):

  ```bash
  curl -s "https://moodle.example.edu/login/token.php" \
    --data-urlencode "username=YOUR_USERNAME" \
    --data-urlencode "password=YOUR_PASSWORD" \
    --data-urlencode "service=moodle_mobile_app"
  ```

  The reply is JSON with a `token` field. An `error` field such as `Invalid login` or `Web services must be enabled` means the site does not allow it.
- **Single sign-on sites.** The password form does not work. The Moodle mobile app flow (`/admin/tool/mobile/launch.php`, part of `tool_mobile`) returns the token to the app through a custom URL. If your site offers a "Security keys" page (Preferences, User account, Security keys) with a "Moodle mobile web service" key, that key is the token.

Put the token in `.env` as `LMS_WS_TOKEN`. Never commit it. If it expires, request a new one. Idle expiry is set by the server and is not verified here.

## Turn it on

```bash
LMS_ENABLED=true
LMS_BASE_URL=https://moodle.example.edu
LMS_WS_TOKEN=<token>
```

`LMS_ENABLED` is the master switch for the bot and the drive service. The gateway only honors it when `DRIVE_UPSTREAM_ENABLED=true` and otherwise ignores it with a warning, so a bot-only setup starts cleanly. Then pick where you want the data:

| You want | Also set |
|---|---|
| Reminders and `/jadwal`, `/tugas`, `/materi` in Telegram | Start the bot profile ([Telegram bot](telegram-bot.md)). |
| LMS tools in ChatGPT or Claude | Start the drive profile, set `DRIVE_UPSTREAM_ENABLED=true` for the gateway, and add the tool names you want to `LMS_TOOL_ALLOWLIST` ([gateway guide](../services/gateway/docs/reference/configuration.md#drive-upstream-and-lms-tools)). |
| Grades (`lms_nilai`) | `LMS_GRADES_ENABLED=true` on every service that should offer it. It is personal data. |
| Submit assignments from Telegram | `LMS_SUBMIT_ENABLED=true` (bot only). Each submission asks for confirmation. |
| Download new course files | `LMS_MATERI_DOWNLOAD_ENABLED=true` (bot). Files are saved under `courses/_materi/` and use LLM quota only if you ingest them. |

Course names from Moodle are cleaned for folder names. `GERBANG_COURSE_LABEL_PRESET=id` also strips Indonesian campus labels. Semester folders use Fall/Spring/Odd/Even and the Indonesian Ganjil/Genap.

## Check what your site allows

The bot ships a read-only probe. It prints the web-service functions your token may call, never the token:

```bash
cd services/bot
LMS_BASE_URL=https://moodle.example.edu LMS_WS_TOKEN=<token> python -m scripts.lms_probe --redact
```

The functions used (all read-only unless noted): `core_webservice_get_site_info`, `core_enrol_get_users_courses`, `core_course_get_contents`, `core_calendar_get_action_events_by_timesort`, `mod_assign_get_assignments`, `mod_assign_get_submission_status`, `mod_forum_get_forum_discussions`, `mod_quiz_get_quizzes_by_courses`, `gradereport_user_get_grade_items`. Submission uses `mod_assign_save_submission` and draft file calls, only with `LMS_SUBMIT_ENABLED`.

## Privacy

The token is sent only in the body of requests to your own Moodle host and is never logged. LMS text that reaches an AI client or an LLM provider is subject to that provider's terms. With the gateway, LMS tools are read-only and rate limited.

More: [bot LMS notes](../services/bot/docs/explanation/lms.md), [drive live LMS tools](../services/drive/docs/explanation/lms-live-tools.md). Real Moodle responses of your site were not available to the project; behavior on your instance is unverified until you run the probe.
