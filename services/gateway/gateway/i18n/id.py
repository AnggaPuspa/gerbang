"""Indonesian gateway messages (OAuth pages and JSON tool errors)."""

MESSAGES = {
    "html.lang": "id",
    # login
    "login.title": "Masuk",
    "login.lead": "Masukkan kata sandi untuk melanjutkan.",
    "login.password": "Kata sandi",
    "login.submit": "Masuk",
    "login.error": "Kata sandi salah atau terlalu banyak percobaan. Coba lagi nanti.",
    # consent
    "consent.title": "Izinkan akses",
    "consent.heading": "Izinkan akses?",
    "consent.lead": "Aplikasi ini meminta akses ke memori Anda.",
    "consent.verified": "Domain terverifikasi: {host}",
    "consent.unverified": (
        "Nama aplikasi ini tidak terverifikasi. Lanjutkan hanya jika "
        "Anda sendiri yang memulai koneksi ini."
    ),
    "consent.local": "Hasil persetujuan dikirim ke aplikasi di perangkat ini (localhost).",
    "consent.row.app": "Aplikasi",
    "consent.row.origin": "Asal klien",
    "consent.row.redirect": "Redirect ke",
    "consent.row.resource": "Sumber daya",
    "consent.row.scopes": "Izin",
    "consent.approve": "Izinkan",
    "consent.deny": "Tolak",
    "scope.mcp": "Membaca dan menulis memori Anda lewat alat MCP.",
    # client details
    "client.origin_dcr": "klien terdaftar (DCR), nama tidak terverifikasi",
    "client.id": "ID klien",
    "client.registered": "Terdaftar",
    # errors
    "error.title": "Permintaan tidak valid",
    "error.hint": "Mulai ulang dari aplikasi.",
    "error.unknown_client": "Klien tidak dikenal.",
    "error.redirect_mismatch": "redirect_uri tidak cocok dengan klien.",
    "error.too_many": "Terlalu banyak permintaan.",
    "error.busy": "Server sibuk. Coba lagi nanti.",
    "error.too_large": "Permintaan terlalu besar.",
    "error.session_expired": "Sesi berakhir. Mulai ulang dari aplikasi.",
    # LMS tool errors (JSON-RPC tool results)
    "lms.unavailable": "Layanan LMS sedang tidak tersedia, coba lagi nanti.",
    "lms.rate_limited": "Terlalu banyak permintaan LMS. Coba lagi dalam {wait} detik.",
}
