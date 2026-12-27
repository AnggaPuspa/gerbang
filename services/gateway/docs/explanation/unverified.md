# Unverified items

All tests run offline with mocks. The following has not been tested against real systems.

- Real ChatGPT OAuth interoperability: the exact redirect URI, the choice between DCR and CIMD, and `iss` behavior.
- Claude custom connector, Claude Code, and Gemini CLI against this gateway. See the [client guide](../guides/connect-clients.md). The legacy `https://claude.com/api/mcp/auth_callback` callback was not confirmed in Anthropic documentation.
- A real Hindsight. The facts in `docs/design.md` come from documentation and the `main` branch source. The development server ran 1.4.0, so tool names must be matched against a real `tools/list`.
- SSE buffering behavior in a real Traefik.
- CSP behavior in a real browser on a production deploy behind Traefik. The pages were checked in Chromium with `tools/smoke_pages.py` (local, http, redirect targets intercepted), including `form-action` on the redirect after POST. Firefox and Safari were not tested.
- CIMD and JWKS fetches over TLS with a pinned IP (tested only with `MockTransport`).
- A real `private_key_jwt` token exchange from ChatGPT: the `aud` value it sends (token endpoint or issuer) and whether the key at `https://chatgpt.com/oauth/jwks.json` matches what the tests assume. The gateway accepts both `aud` values.
- LMS tools through the gateway with real clients: how ChatGPT and Claude handle a merged tool list, and how quickly they refresh a cached list after the drive settings change.
- SSE passthrough of the drive response through a real Traefik. The gateway talks to Drive over the internal Docker network, so Traefik is not in that path, but the 421 host check and the SSE reply were observed only against the Drive code in tests.
- Token expiry or rotation of `DRIVE_UPSTREAM_TOKEN`: a wrong or expired token shows up as the LMS tools disappearing, and was tested only with mocks.
- Which Moodle web service functions the campus instance (`LMS_BASE_URL`, default `https://lms.example.ac.id`, version unknown) exposes to the user's token. The functions exist in Moodle 5.0 stable, but the live tools may fail on this instance.
- The Docker image build (no daemon was available during development, and compose was validated only by parsing the YAML). The test `test_image_carries_static_assets_and_runs_as_1000` checks files only, not a build result.
- Real Moodle responses per function on the campus instance, for each of the nine stage 2 tools. The end-to-end script uses a mocked Moodle (`httpx.MockTransport`) with the real Drive app, so the gateway to Drive path is verified, the Moodle side is not.
- The client tool-list cache: whether ChatGPT and Claude show the stage 2 tools after a refresh, or need the connector to be re-added.
