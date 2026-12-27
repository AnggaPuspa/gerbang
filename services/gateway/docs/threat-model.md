# Model ancaman

Aset: memory bank Hindsight (baca dan tulis), API key upstream, password owner.

| Ancaman | Mitigasi |
|---|---|
| Penyerang tanpa kredensial memanggil `/mcp` | 401 seragam, token di-hash, key statis dibandingkan dengan `hmac.compare_digest` |
| Token untuk resource lain dipakai di sini | Pengikatan `resource`/audience, respons identik untuk semua kegagalan |
| Pencurian kode otorisasi | PKCE S256, kode sekali pakai TTL 60 detik, terikat client dan redirect, pemakaian ulang mencabut token turunan |
| Pengalihan kode ke host penyerang | Redirect URI harus cocok persis dan lolos allowlist, validasi sebelum redirect apa pun |
| Mix-up attack | `iss` di setiap respons otorisasi |
| Klien jahat lewat DCR | Batas jumlah klien tanpa token dengan kedaluwarsa 1 hari, rate limit, allowlist redirect, persetujuan owner dengan menampilkan nama (berlabel tidak terverifikasi), host redirect, awalan id dan waktu registrasi |
| SSRF lewat CIMD | Hanya IP publik, IP dipin, tanpa redirect, batas byte dan waktu, port 443 |
| Brute force password owner | scrypt, lockout per IP dengan backoff dan peluruhan, jeda (bukan penolakan) bila kegagalan global tinggi, pesan error seragam |
| CSRF dan clickjacking di halaman login/consent | Token CSRF terikat sesi, `SameSite=Lax`, `X-Frame-Options: DENY`, `frame-ancestors 'none'`, CSP |
| Pencurian refresh token | Rotasi, deteksi pemakaian ulang, pencabutan keluarga, `revoke-all` |
| Klien OAuth memanggil tool destruktif | Allowlist, denylist, metode tak dikenal ditolak, tidak diteruskan ke upstream |
| Tulis tak sengaja ke bank `default` | `bank_id` eksplisit wajib, tidak ada injeksi, `X-Bank-Id` dibuang |
| Kebocoran rahasia lewat log | Tanpa body, redaksi nilai rahasia dan pola `Bearer` |
| Rahasia klien bocor ke upstream atau sebaliknya | Header disaring dua arah, `Set-Cookie` dan `WWW-Authenticate` upstream tidak diteruskan |
| Serangan browser lintas origin ke `/mcp` | Validasi `Origin` dan `Host` |
| Penyalahgunaan endpoint tanpa autentikasi (`GET /authorize`, `/register`) | Rate limit per IP, batas jumlah sesi dan cache CIMD, cache negatif CIMD |
| IP klien dipalsukan lewat `X-Forwarded-For` | `TRUST_PROXY` hanya dinyalakan di belakang Traefik, container tidak dibuka langsung |
| Habis memori atau sumber daya | Batas body, batas buffer penulisan ulang 4 MB, timeout upstream, `mem_limit` 128m |

Di luar cakupan: kompromi host atau Docker, kompromi akun Coolify, password owner yang lemah, penyerang yang memegang key statis (mendapat akses `full` bila kebijakan `full`), kerentanan di Hindsight sendiri.

## Pembaruan tinjauan v2

- **Respons tools/list gagal terbuka.** Untuk prinsipal terbatas, respons `tools/list` yang bukan JSON atau SSE, JSON yang tidak terurai, hasil tanpa daftar `tools`, atau jawaban yang hilang dijawab 502 generik. Pada SSE, event yang tidak bisa ditulis ulang dibuang dan aliran diakhiri. Respons `error` JSON-RPC dan status 4xx dengan badan JSON tanpa `result` diteruskan. Kunci statis tanpa mode allowlist tidak terpengaruh.
- **Penimpaan dokumen.** `update_mode` bawaan Hindsight adalah `replace`. Klien OAuth yang mengirim `document_id` pada `retain` atau `sync_retain` harus menyertakan `update_mode=append`, jika tidak ditolak dengan -32602. Tanpa `document_id`, dokumen baru dibuat sehingga tidak ada yang tertimpa. Sisa risiko: `append` masih bisa menambahkan teks ke dokumen yang ada.
- **Argumen lain.** Hanya `bank_id`, `document_id` dan `update_mode` yang dibatasi. `context`, `timestamp`, `tags`, `metadata`, `strategy` dan `observation_scopes` menambah atau melabeli data tanpa menghapus yang lama, jadi tidak diperiksa. Keputusan ini perlu ditinjau ulang bila Hindsight menambah argumen yang mengubah atau menghapus data.

## Pembaruan: CIMD private_key_jwt

| Ancaman | Mitigasi |
|---|---|
| Alg confusion (`alg: none`, HS256 dengan kunci publik atau secret yang dikendalikan klien, alg yang tidak dideklarasikan) | `alg` harus ada di daftar RS256/ES256 milik klien, `jwt.decode` dipanggil dengan satu algoritma, kunci hanya dari JWKS bertipe RSA atau EC, tidak pernah `client_id` atau secret |
| Replay assertion | `jti` wajib dan sekali pakai, disimpan atomik (primary key gabungan) setelah tanda tangan valid, umur dibatasi, baris per klien dibatasi, baris kedaluwarsa dihapus purge |
| Tabel `jti` diisi penyerang | Penyimpanan hanya setelah tanda tangan terverifikasi, batas 1000 baris hidup per klien |
| SSRF lewat `jwks_uri` | Fetcher yang sama dengan CIMD: https, IP publik yang dipin, tanpa redirect, batas ukuran dan waktu. `jwks_uri` bukan https atau berisi query/fragment membuat `private_key_jwt` tidak bisa dipakai. Log tidak memuat URL atau isi |
| Peracunan cache JWKS | Cache hanya diisi dari fetch yang lolos validasi bentuk (maks 20 kunci, tanpa material privat, RSA >= 2048 bit atau EC P-256, `use=sig`). Cache memori per `jwks_uri`, TTL terbatas, kegagalan di-cache 60 detik. Kompromi host klien (chatgpt.com) di luar cakupan |
| Rotasi kunci dan DoS lewat `kid` acak | Satu fetch ulang per 60 detik per `jwks_uri`. Sisanya memakai cache lalu gagal `invalid_client` |
| Mengaku sebagai klien lain | `iss` dan `sub` harus sama dengan `client_id` yang dikenali, parameter `client_id` bila ada harus cocok, `aud` harus token endpoint atau issuer |
| Menurunkan klien rahasia ke publik | Klien yang hanya mencantumkan `private_key_jwt` tidak boleh memakai `none`. Klien yang mencantumkan `none` boleh, dan PKCE S256 tetap wajib. Itu pilihan klien sesuai draft |
| Rahasia bersama pada klien CIMD | Dokumen dengan `client_secret_*`, `client_secret`, atau `jwks` bersama `jwks_uri` ditolak |

## Pembaruan: halaman OAuth bergaya, aset statis, proxy logo

| Ancaman | Mitigasi |
|---|---|
| SSRF lewat `logo_uri` di dokumen CIMD | Fetch logo memakai aturan yang sama dengan CIMD: https, hanya IP publik yang dipin saat konek (anti DNS rebinding), tanpa redirect, batas ukuran dan waktu (2 detik). Kegagalan di-cache 300 detik. Draft CIMD 10.7 melarang fetch ke IP khusus |
| Logo berbahaya atau bukan gambar | Hanya PNG, JPEG, WebP, GIF yang lolos pemeriksaan magic byte. SVG dan tipe lain ditolak. Respons disajikan dengan `nosniff` dan tipe hasil deteksi, bukan header dari klien. Jika gagal, tampil inisial |
| Pelacakan pengguna oleh pemilik `logo_uri` | Browser hanya meminta `/client-logo/<kunci>` ke gateway (`img-src 'self'`). Pemilik logo hanya melihat fetch dari gateway, di-cache |
| Path traversal di `/static/` | Daftar berkas dibaca sekali saat start dari `css/`, `fonts/`, `img/` dan tiga ikon akar. Request hanya dicocokkan ke kunci daftar itu (tidak membuka path dari input), sehingga `..`, path absolut, symlink keluar, dan berkas lain 404 |
| Konten aktif lewat aset statis | Ekstensi dibatasi `.css .woff2 .svg .png`, SVG disajikan dengan `default-src 'none'; sandbox`, `nosniff` di semua respons |
| Consent phishing: klien meniru aplikasi terkenal | Nama dan logo adalah klaim klien (draft CIMD 10.10). Halaman selalu menampilkan hostname `client_id` dan host redirect, lencana domain hanya untuk CIMD, klien DCR ditandai tidak terverifikasi, redirect localhost diberi catatan. Sisa risiko: pengguna tetap bisa menyetujui klien yang salah, dan CIMD tidak mencegah penyamaran lewat redirect localhost (spec MCP) |
| Injeksi HTML atau CSS lewat `client_name`, scope, URL, atau metadata lain | Semua nilai di-escape (`html.escape`) sebelum masuk halaman, scope yang tidak dikenal tampil di `<code>`. Tanpa gaya inline, `style-src 'self'` memblokir `<style>` atau atribut `style` yang lolos. `base-uri 'none'`, `default-src 'none'` dan tanpa JavaScript. Dicakup tes di `tests/test_pages.py` |
| Clickjacking halaman login dan consent | `frame-ancestors 'none'` dan `X-Frame-Options: DENY` di semua halaman (RFC 9700 4.16) |
| Data form dikirim ke tujuan lain lewat injeksi `<form>` | `form-action 'self'` (consent: ditambah origin redirect yang sudah divalidasi) |
| Sumber daya eksternal (font, CDN) membocorkan kunjungan | Tidak ada. Smoke test Chromium memastikan tidak ada request ke origin lain |
| Cache `/static/` basi setelah aset diganti | URL CSS memuat `?v=<hash isi>` dan berkas dilayani `immutable`, jadi versi baru punya URL baru |

Di luar cakupan: kompromi `chatgpt.com` atau host klien lain, ekstensi browser yang mengubah halaman.

## Update: LMS tools through the drive upstream (English)

Asset added: the Drive server bearer token (`DRIVE_UPSTREAM_TOKEN`) and the LMS data of the owner. Applies only when `DRIVE_UPSTREAM_ENABLED=true`. Design: [Multi-upstream and LMS tools](design.md#multi-upstream-and-lms-tools).

| Threat | Mitigation |
|---|---|
| Confused deputy: a client uses the gateway's own Drive credential to reach something it is not meant to reach | The gateway calls only `tools/list` and `tools/call` on Drive. It calls only exact names in `LMS_TOOL_ALLOWLIST`, so no other Drive tool (file tools, write tools) is reachable. Every call needs a valid gateway token first. Arguments are passed as given, and Drive enforces its own limits on them. |
| Token passthrough: the client token goes to Drive, or the Drive token goes to the client | The gateway builds its own request headers for Drive (own Bearer, fixed content type and accept). No client header is relayed. Nothing from Drive's response headers is relayed. The Drive token is never in any client response, log line, or error text. |
| Session or cookie fixation through Drive | `Mcp-Session-Id` from the client is not forwarded. `Set-Cookie` and session ids from Drive are dropped, and the HTTP client cookie jar is cleared after every response. |
| Prompt injection through LMS content (assignment text, announcements, material names) | LMS content is treated as data. Each LMS tool description carries a notice, and the instructions say not to retain LMS content unless the user asks. All LMS tools are read-only, and there is no submit or write tool. Residual risk: the model may still follow injected text. See [residual risks](explanation/residual-risks.md). |
| SSRF or internal URL abuse through configuration | `DRIVE_UPSTREAM_MCP_URL` is set only by the operator and is never built from client input, tool arguments, or Drive responses. The drive client does not follow content from Drive to other hosts. Use an internal Docker name, not a public domain. |
| Upstream failure takes down memory tools or logs clients out | Drive failures are isolated: timeout, bounded concurrency, response size cap, circuit breaker. The tool list falls back to Hindsight only. A failed call is a tool error with an Indonesian message, never an HTTP 401 or 5xx. |
| Abuse or runaway loops against the LMS | Per-client rate limits (30 per minute snapshot, 10 per minute live), concurrency limit of 4 toward Drive, and one audit line per `tools/call` with principal kind, client label, upstream, tool, result, and duration. Arguments and results are never logged. |
| Tool-name confusion: a lookalike or differently cased name reaches the wrong upstream, or a Drive tool shadows a Hindsight tool | LMS names match exactly and case-sensitively. The gateway lists only allowlisted names, rebuilt from its own config. Unknown names get `-32602` and are never forwarded. The `TOOL_DENYLIST` wins over the LMS allowlist. |
| Upstream annotations claim a tool is safe | Annotations from Drive are discarded. The gateway sets `readOnlyHint: true` and `openWorldHint` from `LMS_TOOL_LIVE`. |
| Log injection through a hostile tool name | A tool name that is not allowlisted is logged only as a 12-character hash and its length. |
| Drive host check rejects the gateway (HTTP 421) | Not an attack, but a deployment failure: add the internal host name to Drive's `MCP_ALLOWED_HOSTS`. Do not disable the host check. |

Out of scope: a compromised Drive server (it can return any content), a leaked `DRIVE_UPSTREAM_TOKEN` (rotate it in both services), and the campus LMS itself.
