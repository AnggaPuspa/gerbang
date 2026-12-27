# OAuth pages

The login, consent, and error pages use the Gerbang visual identity: dark theme, the Hanken Grotesk and Caveat fonts, and a lavender accent. Examples are in `docs/ui-screenshots/` (desktop 1280x800 and phone 390x844). To change them, see [Customize the OAuth pages](../guides/customize-oauth-pages.md).

- **Assets on the gateway itself.** CSS, fonts, and icons live in `gateway/static/` (about 108 KB) and are copied into the image by `COPY gateway ./gateway`. They are served under `/static/...` from a file list read once at startup (only `css/`, `fonts/`, `img/`, and three icon files in the root, with extensions `.css .woff2 .svg .png`). Any other path returns 404, and no path is ever read from the request. There is no CDN, no JavaScript, and nothing is written to disk at runtime (safe with `read_only: true`).
- **Page CSP:** `default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self'; base-uri 'none'; form-action 'self'` (on the consent page the redirect origin is added) `; frame-ancestors 'none'`. There is no `unsafe-inline`.
- **CIMD client logo.** The browser never loads the `logo_uri` from the client document directly. The gateway fetches it itself (public IPs only, no redirects, size limit, only PNG, JPEG, WebP, and GIF pass the magic byte check, at most 256 KiB), keeps it in a memory cache, and serves it from `/client-logo/<key>`. If that fails, the page shows the client name initials and the flow still works.
- **Browser smoke check.** `tools/smoke_pages.py` is described in [Customize the OAuth pages](../guides/customize-oauth-pages.md#visual-check).

For CSP symptoms see [Troubleshooting](../operations/troubleshooting.md#pages-render-without-styles-or-fonts).
