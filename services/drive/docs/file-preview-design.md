# Pratinjau file: viewer di browser dan Telegram Web App

## Tujuan

Bot Telegram `gerbang-bot` perlu tombol "Buka" (Web App) yang menampilkan file Drive di dalam Telegram. Drive MCP membuat link sementara bertanda tangan lewat tool `create_preview_link`, lalu melayani viewer dan byte file di `/p/`. Kontrak lengkap untuk konsumen ada di README bagian "Pratinjau file".

Batasan: tanpa database baru, tanpa mengubah tool MCP lama, tanpa CDN pihak ketiga saat runtime (kecuali SDK Telegram), dan file tetap hanya terbaca (tidak ada penulisan).

## Keputusan backend

| Keputusan | Pilihan | Alternatif dan trade-off |
| --- | --- | --- |
| Token di path atau query | Di path: `/p/<token>`, `/p/<token>/raw` | Query (`?t=`) lebih mudah di-parse, tetapi lebih sering ikut tercatat di log proxy, Referer, dan analitik. Di path, redaksi log cukup satu regex dan URL relatif viewer ke `/raw` tetap sederhana. Kelemahan: token tetap muncul di access log Traefik (lihat catatan deploy). |
| Bentuk token | `base64url(JSON{v,p,e,n}).base64url(HMAC-SHA256)`, tanpa state | Tabel token di SQLite bisa dicabut satu per satu, tetapi menambah state dan tulis disk. Tanpa state, pencabutan hanya lewat ganti kunci. Dipilih tanpa state karena TTL pendek (default 30 menit). |
| Turunan kunci | `PREVIEW_SIGNING_KEY` bila diisi, bila tidak `HMAC(DRIVE_MCP_TOKEN, "drive-mcp/preview/v1")` | Memakai Bearer mentah sebagai kunci mencampur dua fungsi: bocornya link tidak membocorkan Bearer, tetapi sebaliknya Bearer yang bocor bisa memalsukan link. Subkey berkonteks memisahkan penggunaan. Kunci eksplisit memisahkan sepenuhnya dan bisa diputar tanpa mengganti Bearer. |
| Masa berlaku | Default 30 menit, maks 1440. Tanpa toleransi setelah `e`. Token dengan `e` lebih dari TTL maks + 60 detik ke depan ditolak | Toleransi jam menambah jendela serangan. Batas ke depan mencegah token "abadi" bila kunci bocor. |
| Satu jawaban untuk token buruk dan kedaluwarsa | Keduanya 401 dengan teks "Link pratinjau sudah kedaluwarsa. Minta ulang di chat Telegram." | Membedakan keduanya membantu penyerang menyelidiki tanda tangan. Bagi pengguna, tindakannya sama: minta link baru. |
| Multi-range | Beberapa rentang dalam satu `Range` diabaikan, jawaban 200 penuh | RFC 9110 membolehkan server mengabaikan Range. 206 `multipart/byteranges` menambah kode dan celah (permintaan rentang tumpang tindih untuk memperbesar respons). pdf.js dan browser hanya mengirim satu rentang. |
| Symlink | 403 (`O_NOFOLLOW`, buka per segmen dengan `dir_fd`), diperiksa ulang tiap request | Memakai `realpath` lalu cek prefix rentan terhadap TOCTOU (file diganti symlink setelah dicek). Membuka tanpa mengikuti symlink dari fd root menutup celah itu. Biayanya: butuh `dir_fd` dan `O_NOFOLLOW`; bila tidak ada, pratinjau mati dengan peringatan log. |
| CSP viewer | `script-src 'self' 'nonce-X' 'wasm-unsafe-eval' https://telegram.org`, `style-src 'self' 'unsafe-inline'`, `img/font/connect 'self'`, `frame-ancestors` hanya domain Telegram, `base-uri 'none'`, `form-action 'none'` | Alasan `wasm-unsafe-eval` dan `unsafe-inline` untuk style dijelaskan di bagian CSP di bawah. `frame-ancestors` membatasi siapa yang boleh membingkai viewer (WebView Telegram web). |
| CSP `/raw` | `sandbox; default-src 'none'` (SVG ditambah `style-src 'unsafe-inline'`), `Cross-Origin-Resource-Policy: same-origin`, `Content-Type` tetap dari tabel | Mengandalkan `mimetypes` tergantung OS. Tabel tetap membuat file sumber (`.py`, `.js`) selalu `text/plain`. |
| Batas ukuran | `PREVIEW_MAX_MB` (default 100) untuk semua. Teks, kode, CSV, Markdown maks 5 MB (tetap) | Teks dimuat utuh ke halaman, sehingga 100 MB akan membekukan WebView. Batas dicek saat link dibuat (error tool) dan lagi tiap request (413). |
| Log akses | Filter `RedactPreviewTokens` pada `uvicorn.access` mengganti token dengan `/p/[redacted]`. Aset `/p/static/` tidak diredaksi | Mematikan access log menghilangkan jejak operasional. Redaksi mempertahankan metode, status, dan ukuran. Log audit aplikasi hanya mencatat path file, bukan token. |
| Autentikasi `/p/` | Dikecualikan dari middleware Bearer lewat awalan `/p/`, dan rute catch-all `/p/{rest}` menjawab 404 | Tanpa catch-all, path tak dikenal di bawah `/p/` bisa jatuh ke mount MCP. |

## Threat model

| Ancaman | Mitigasi |
| --- | --- |
| Link bocor (screenshot, forward, log proxy) | TTL pendek, terikat satu path, `Referrer-Policy: no-referrer`, redaksi log aplikasi. Sisa risiko: pemegang link bisa membaca file sampai kedaluwarsa, dan tidak ada pencabutan per link. |
| Pemalsuan token | HMAC-SHA256, `compare_digest`, base64 kanonik, panjang maks 8192, versi dan tipe field divalidasi. |
| Path traversal, file tersembunyi | `Drive.normalize` menolak `..`, NUL, nama diawali titik. Path kanonik dari token dinormalisasi ulang tiap request. |
| Symlink keluar root, TOCTOU | `O_NOFOLLOW` per segmen dengan `dir_fd`, `fstat` pada fd yang sudah terbuka, bukan path. |
| FIFO atau device | `O_NONBLOCK` saat open, lalu hanya file reguler yang diterima. |
| File sensitif | Hanya allow-list ekstensi. `bridge.db` dan path yang dilindungi (default dan `DRIVE_PROTECTED_PATHS`) ditolak. |
| XSS lewat isi file | Tanpa renderer buatan, DOMPurify, `textContent`, SVG hanya lewat `<img>`, `/raw` dalam sandbox, CSP tanpa inline script dan eval. Diuji dengan payload XSS di browser. |
| Penyalahgunaan Range, DoS | Satu rentang, chunk 64 KiB lewat `pread`, fd ditutup saat klien putus, batas ukuran. Tidak ada pembatasan laju per IP (bergantung pada proxy). |
| Pembingkaian oleh situs lain | `frame-ancestors` hanya domain Telegram. |
| Kebocoran lewat CSS atau request pihak ketiga | `img-src`, `font-src`, `connect-src` hanya `'self'`; gambar remote di Markdown diganti placeholder. |
| Kunci bocor | Ganti `PREVIEW_SIGNING_KEY` untuk membatalkan semua link. Token dengan expiry terlalu jauh ditolak. |

## Keputusan frontend

Bagian ini mencatat keputusan frontend (FEAT-003). Rute backend (`/p/{token}`, `/p/{token}/raw`, `/p/static/*`) dijelaskan di kode `app/preview/routes.py`.

## Prinsip

- Tidak ada renderer buatan sendiri. Setiap format dirender oleh library matang yang dimuat malas (lazy) hanya saat jenis file itu dibuka. `viewer.js` hanya glue (sekitar 700 baris termasuk handler zoom gambar).
- Semua isi file masuk ke DOM lewat `textContent`, DOMPurify, atau library yang membangun node DOM sendiri.
- Library di-vendor (versi dipin, minified, sha256 di `app/static/preview/vendor/manifest.json`), tanpa CDN pihak ketiga saat runtime. Dibuat ulang dengan `python tools/vendor.py`. Daftar lengkap dan lisensi: `THIRD_PARTY_NOTICES.md`.

## Pilihan per format

| Format | Library | Catatan |
| --- | --- | --- |
| PDF | pdfjs-dist 6.5.438 | Render per halaman dengan IntersectionObserver (halaman jauh dilepas), `getDocument({url})` memakai Range ke `/raw` (`rangeChunkSize` 256 KiB, `disableAutoFetch`, stream aktif), `isEvalSupported:false`, zoom +/-/lebar, pencarian teks (halaman dan span teks yang cocok disorot). cMaps dan standard fonts tidak dikirim (hemat sekitar 2 MB): PDF CJK tanpa font tertanam dan font standar non-embedded bisa tampil kurang tepat. |
| Markdown | marked 18.4.4 + DOMPurify 3.5.2 + highlight.js 11.13.0 + KaTeX 0.19.1 + mermaid 13.0.0 | Rumus lewat ekstensi marked kecil yang menaruh teks TeX ke elemen `.math` (di-escape), lalu `katex.render` dengan `trust:false`. Mermaid hanya dimuat bila ada blok ```mermaid, `securityLevel:'strict'`, `htmlLabels:false`, hasil SVG disanitasi ulang tanpa `foreignObject`. |
| Gambar | `<img>` + handler pointer 60 baris | SVG hanya lewat `<img>` (skrip tidak jalan), tidak pernah inline/object/embed. Pinch, pan, wheel, ketuk dua kali. Library pinch-zoom tidak dipakai karena menambah puluhan KB untuk kebutuhan sesederhana ini. |
| Teks/kode | highlight.js | Dihighlight setelah di-escape oleh hljs, batas tampil 5 MB (dibaca dengan Range), highlight hanya sampai 512 KB. |
| CSV | PapaParse 5.7.2 | Tabel lewat `textContent`, maks 5000 baris dan 100 kolom, header sticky, kotak cari. |
| DOCX | docx-preview 0.4.1 + JSZip 3.10.2 | Gambar jadi data URI (`useBase64URL`), hasil di-DOMPurify, CSS dibersihkan dari `@import` dan `url()` non-data. Halaman diskalakan agar muat lebar layar. mammoth tidak dipilih karena membuang layout (tabel/halaman) dan docx-preview sudah cukup. |
| XLSX | SheetJS 0.20.3 (build mini dari cdn.sheetjs.com) | Versi npm `xlsx` 0.18.5 usang dan punya CVE (prototype pollution, ReDoS), jadi dipakai tarball resmi cdn.sheetjs.com. Opsi `cellFormula/cellHTML/cellStyles:false`, `sheetRows` 2001, tampil maks 2000 baris x 100 kolom, sel lewat `textContent`, tidak ada evaluasi rumus. Build mini tidak membaca XLS lama (ekstensi itu memang tidak didukung backend). |

## Sanitasi markdown dan DOCX

DOMPurify dengan `FORBID_TAGS` (style, form, iframe, object, embed, svg, math, link, meta, base, button, ...), `FORBID_ATTR:['style']` untuk markdown, `SANITIZE_NAMED_PROPS`, dan hook: tautan hanya `http(s)`/`mailto`/`#` dengan `rel="noopener noreferrer" target="_blank"`, gambar hanya `data:image/(png|jpeg|gif|webp);base64` (gambar remote diganti placeholder, jadi tidak ada beacon), input hanya checkbox disabled, atribut `style` berisi `url(`/`expression` dibuang.

Catatan teknis: DOMPurify menguji setiap nilai atribut yang tidak ada di daftar aman bawaan (misalnya `type`) terhadap `ALLOWED_URI_REGEXP`. Pola yang hanya berisi skema tidak boleh dipakai karena merusak atribut biasa (checkbox kehilangan `type`). Dipakai pola bawaan tanpa skema selain http(s)/mailto.

## CSP dan perubahan di backend

- `script-src 'self' 'nonce-X' 'wasm-unsafe-eval' https://telegram.org`. `wasm-unsafe-eval` diperlukan pdf.js untuk decoder JBIG2/OpenJPEG/qcms (WebAssembly). Ini tidak mengizinkan `eval()` atau `new Function()`.
- `style-src 'self' 'unsafe-inline'` (sebelumnya memakai nonce). KaTeX, mermaid, dan docx-preview menghasilkan atribut `style` dan elemen `<style>` yang tidak bisa diberi nonce. Style tidak bisa menjalankan skrip, dan `img-src`, `font-src`, `connect-src` tetap `'self'` sehingga CSS tidak bisa membocorkan data ke pihak ketiga. Skrip tetap ketat (tanpa inline, tanpa eval).
- Aset statis di `vendor/` (versi ada di path) di-cache setahun `immutable`. `viewer.js` dan `viewer.css` tidak berversi, sehingga memakai `Cache-Control: no-cache` (revalidasi dengan ETag).
- `/raw` tetap memakai `sandbox; default-src 'none'`, jadi SVG yang dibuka langsung tidak menjalankan skrip.

## Telegram Web App SDK

Dokumentasi resmi menyarankan memuat `https://telegram.org/js/telegram-web-app.js` di `<head>` sebelum skrip lain. Keputusan: tetap dimuat dari telegram.org (bukan di-vendor, supaya selalu cocok dengan klien Telegram dan CSP hanya mengizinkan host itu), tetapi disuntikkan dari `viewer.js` dengan batas tunggu 1,5 detik agar halaman tetap tampil bila telegram.org tidak terjangkau. Di luar Telegram SDK mendefinisikan `WebApp` dengan `platform:"unknown"` dan skema terang palsu, jadi objek itu diabaikan dan `prefers-color-scheme` dipakai. Di dalam Telegram: `ready()`, `expand()`, `themeParams` ke variabel CSS (nilai divalidasi `#hex`), event `themeChanged`, tombol Unduh memakai `downloadFile` (Bot API 8.0+) atau `openLink`, tautan eksternal lewat `openLink`.

## Ukuran

Total `app/static`: 6,20 MB vendor + sekitar 35 KB glue. Terbesar: mermaid 2,66 MB (hanya diunduh bila ada diagram), pdf worker 1,27 MB, pdf.js 0,47 MB, wasm 0,42 MB, SheetJS mini 0,28 MB, KaTeX 0,3 MB dengan font woff2. Rincian per file ada di `THIRD_PARTY_NOTICES.md`. Pilihan: mermaid dipertahankan (dimuat malas) daripada dibuang, dengan konsekuensi tambahan sekitar 2,7 MB di image Docker; layer gzip lebih kecil. Untuk mengurangi, hapus baris mermaid di `tools/vendor.py` dan `V.mermaid` di `viewer.js` (diagram tetap tampil sebagai kode).

## Pengujian

- `tests/test_preview_vendor.py` (tanpa browser): `viewer.html` tanpa skrip/handler inline dan tanpa host eksternal, file yang direferensikan ada, checksum manifest cocok, setiap file vendor tercatat, `THIRD_PARTY_NOTICES.md` lengkap.
- `tools/smoke_viewer.py` + `tools/smoke_viewer.mjs`: Chromium headless 390x844 (Playwright, dipasang di luar repo) membuka fixture tiap tipe dengan payload XSS (script, onerror, onload, javascript: link, iframe srcdoc, `\href` KaTeX, formula CSV/XLSX, docx dengan hyperlink `javascript:`), memeriksa `window.__xss` tidak terdefinisi, tidak ada dialog, tidak ada request ke host asing, dan isi ter-render. Screenshot di `docs/preview-screenshots/`.

## Verifikasi

- `.venv/bin/pytest -q` pada FEAT-004: 518 lulus, 1 gagal (`tests/test_tools.py::test_get_file_info`). Kegagalan itu sudah ada sebelum fitur pratinjau dan tidak terkait.
- Jumlah tool diuji di `tests/test_preview_tool.py`: 11 (baca), 16 (tulis), 10 bila `PREVIEW_ENABLED=false`.
- Smoke test browser (Chromium headless) untuk semua tipe, lihat bagian Pengujian.
- Pesan ToolError di README diambil dengan memanggil `PreviewService.create_link` pada Drive sementara.

## Yang belum terverifikasi

- WebView Telegram asli (iOS, Android, Desktop): perilaku `expand()`, `downloadFile`, gestur zoom, dan pemuatan SDK belum dicoba.
- Traefik asli: rute `/p/`, penerusan header, Range lewat proxy, dan access log Traefik yang masih mencatat token.
- `docker build`: tidak ada Docker di sandbox, jadi `COPY app ./app` yang membawa `app/static` (sekitar 6 MB) belum diuji di image.
- Firefox dan Safari: hanya Chromium yang dipakai.
- Beban: tidak ada uji beban atau pembatasan laju untuk `/p/`.

## Sumber

Dokumen yang dibuka dan dipakai (diakses saat implementasi):

- Telegram Mini Apps, inisialisasi dan objek `WebApp`: https://core.telegram.org/bots/webapps
- MDN, HTTP range requests: https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Range_requests
- DOMPurify README (ALLOWED_URI_REGEXP, SANITIZE_NAMED_PROPS, hooks): https://github.com/cure53/DOMPurify
- SheetJS, instalasi standalone dan build mini (cdn.sheetjs.com sebagai sumber resmi, vendoring dianjurkan): https://docs.sheetjs.com/docs/getting-started/installation/standalone
- Paket npm dan lisensinya, dibaca dari `package.json`/`LICENSE` hasil unduhan: pdfjs-dist (https://github.com/mozilla/pdf.js), marked (https://github.com/markedjs/marked), highlight.js (https://github.com/highlightjs/highlight.js), KaTeX (https://github.com/KaTeX/KaTeX), mermaid (https://github.com/mermaid-js/mermaid), docx-preview (https://github.com/VolodymyrBaydalka/docxjs), JSZip (https://github.com/Stuk/jszip), PapaParse (https://github.com/mholt/PapaParse)
- Opsi API pdf.js (`rangeChunkSize`, `disableAutoFetch`, `wasmUrl`, `TextLayer`) dipastikan dari kode `pdf.min.mjs` yang dikirim dan lewat uji browser, bukan dari halaman dokumentasi terpisah.
