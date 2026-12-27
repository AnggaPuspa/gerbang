# Customize the OAuth pages

Change the fonts or logo of the login, consent, and error pages, and check the result visually. For how the pages work, see [OAuth pages](../explanation/oauth-pages.md).

## Replace the font

1. Put the new `.woff2` file in `gateway/static/fonts/`.
2. Change `@font-face` in `gateway/static/css/app.css`.
3. Add the file to `FILES` if the allowlist does not pick it up automatically (see `gateway/static_routes.py`).
4. Update `THIRD_PARTY_NOTICES.md` with the license.
5. Rebuild the image.

## Replace the logo

Replace `gateway/static/img/logo.svg` (used in the page header) and the icons in the root of `gateway/static/` (`favicon.svg`, `apple-touch-icon.png`, `icon-512.png`). Keep the file names the same. CSS URLs use a `?v=<content hash>` parameter, so browser caches refresh with the change.

## Visual check

`tools/smoke_pages.py` opens every page in Chromium, confirms there are no requests to other domains and no CSP violations in the console, tries Allow and Deny, and refreshes the screenshots in `docs/ui-screenshots/`. It needs `pip install playwright` and `playwright install chromium` in a local virtual environment. Playwright is not in the requirements files.

If pages render without styles, see [Troubleshooting](../operations/troubleshooting.md#pages-render-without-styles-or-fonts).
