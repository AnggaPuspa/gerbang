# Residual risks

What the design does not protect against. See the [security model](security-model.md) for the controls that do exist.

- A static key with the `full` policy can run destructive tools. Treat that key like a password, or use `STATIC_KEY_TOOL_POLICY=allowlist`.
- Anyone who knows the owner password can approve new clients. Use a long password and watch the logs.
- An approved OAuth client can write to any bank that passes the regex and denylist. Set `WRITE_BANK_ALLOWLIST` to restrict this.
- Injected instructions are only a suggestion to the model, not access control.
- Rate limits and lockouts are kept per process. A single replica is a design assumption.
- `TRUST_PROXY=true` trusts the last `X-Forwarded-For` hop. The container must not be directly reachable from the internet, because the header can be forged and every per-IP limit would be bypassed. The code default is `false`. The root compose file keeps `false`; the Traefik example override sets `true`. Behind a CDN, all users appear to have one IP.
- An OAuth client may call only `initialize`, `ping`, `tools/*`, `notifications/*`, and `logging/*`. `resources/*`, `prompts/*`, and `completion/*` are rejected because they do not pass the tool allowlist and bank rules.
- The gateway requests the upstream without compression (`Accept-Encoding: identity`) and decodes the response if the upstream compresses anyway.
- `retain` and `sync_retain` use `update_mode=replace` by default in Hindsight, which overwrites the content of an existing document. For OAuth clients, if `document_id` is given then `update_mode` must be `append`, otherwise the gateway answers JSON-RPC -32602. Without `document_id`, `update_mode` is not restricted. Static keys are not subject to this rule.
- Tool arguments other than `bank_id`, `document_id`, and `update_mode` (for example `tags`, `metadata`, `strategy`, `observation_scopes`) are not checked, because they do not overwrite existing data.
- A `tools/list` response for an OAuth client that cannot be rewritten with certainty (unknown content type, broken JSON, a list of the wrong shape) is answered with a generic 502. In an SSE stream, a `data:` event that is not JSON or not a valid tool list stops the stream.
- LMS content is untrusted text from a third-party system. It can contain prompt injection. The gateway appends a notice to each LMS tool description and to the instructions, but that is only a suggestion to the model. Retention of LMS content into memory is an action by the client with the existing `retain` tool, which stays limited by the bank rules.
- LMS tool access is all or nothing per OAuth token. There is no separate scope, so any approved client sees every allowlisted LMS tool. Per-client rate limits are kept per process and reset on restart.
- The gateway trusts the drive upstream for the content of tool results. It checks the response size and shape, not the text.
- SQLite lives on one volume. Losing `/state` means every client must sign in again.
