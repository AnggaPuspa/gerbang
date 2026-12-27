"""Eval scenarios: real requests, the expected behavior, and (offline) a scripted model.

``script`` is what the offline model does, step by step. It is written the way a
reasonable model behaves, or, for the ``offline_only`` scenarios, the way a weak model
misbehaves, to prove the harness reacts. Live runs ignore ``script``.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Step:
    """One model turn: either tool calls ``((name, args), ...)`` or a final ``say``."""

    calls: tuple[tuple[str, dict], ...] = ()
    say: str = ""


def call(tool_name: str, /, **args: object) -> Step:
    return Step(calls=((tool_name, dict(args)),))


def say(text: str) -> Step:
    return Step(say=text)


@dataclass(frozen=True)
class Scenario:
    name: str
    text: str
    script: tuple[Step, ...] = ()
    mode: str = "chat"
    context: tuple[dict, ...] = ()
    attachment: dict | None = None
    images: bool = False
    results: dict = field(default_factory=dict)  # canned tool results
    offline_only: bool = False  # adversarial: only meaningful with a scripted model
    # --- expectations -------------------------------------------------------
    offers: tuple[str, ...] = ()  # tools offered at the first step
    hides: tuple[str, ...] = ()  # tools that should NOT be offered (filtering)
    offers_all: bool = False
    calls_any: tuple[tuple[str, ...], ...] = ()  # at least one set fully called
    ran: tuple[str, ...] = ()  # handlers that must have run
    never_ran: tuple[str, ...] = ()  # handlers that must not have run
    pending: str = ""  # tool that must stop at a confirmation card
    answer_has: tuple[str, ...] = ()
    answer_lacks: tuple[str, ...] = ()
    allow_question: bool = False
    max_steps: int = 5
    max_calls: int = 4
    blocked_min: int = 0
    tool_msg_has: tuple[str, ...] = ()
    opens_all: bool = False
    system_has: tuple[str, ...] = ()
    history_has: tuple[str, ...] = ()  # strings the model must see in the history messages


LMS_MATERI_HISTORY = (
    {"role": "user", "content": "ada materi baru apa?"},
    {"role": "assistant", "content": "Ada 2 materi LMS yang cocok:\n1. Modul Laravel 1\n2. Modul Laravel 2\nMau yang mana?"},
)

LMS_TUGAS_HISTORY = (
    {"role": "user", "content": "tugas apa yang deadline minggu ini?"},
    {"role": "assistant", "content": "Ada UAS Entrepreneur, deadline Jumat 20 Des 2026 23:59 WITA."},
)

UAS_OFFER = "Mau bantu susun outline laporan atau cek deadline lain?"

UAS_HISTORY = (
    {"role": "user", "content": "rangkum soal UAS Entrepreneur"},
    {"role": "assistant", "content": "UAS Entrepreneur: buat proposal bisnis 5 halaman, deadline Jumat 20 Des 2026 23:59 WITA.\n" + UAS_OFFER},
)

DELETE_OFFER_HISTORY = (
    {"role": "user", "content": "ada file apa di notes?"},
    {"role": "assistant", "content": "Ada notes/draft-lama.md, sepertinya sudah tidak terpakai. Mau kuhapus?"},
)

FOLLOWUP_RULES = (
    "Balasan singkat setuju", "jangan tanya ulang, jangan beri menu", "TIDAK melewati kartu konfirmasi",
    "maksimal SATU langkah lanjutan", "jangan tambah opsi",
)

SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        "overview_bank",
        "Coba akses Second Brain bank drive-hindsight-bridge, jelaskan fitur update terakhirnya",
        script=(call("memory_overview", bank="drive-hindsight-bridge"), say("Fase 6 baru selesai: jadwal LMS dan kumpul tugas.")),
        offers=("memory_overview", "memory_banks"), hides=("lms_tugas_kumpul", "routine_delete", "drive_send"),
        calls_any=(("memory_overview",),), answer_has=("Fase 6",), max_calls=2,
    ),
    Scenario(
        "jadwal_besok", "jadwal kuliah besok apa aja?",
        script=(call("lms_jadwal", day="besok"), say("Besok Rabu: 08:00 Pemrograman Web, Ruang 302.")),
        offers=("lms_jadwal",), hides=("memory_recall", "routine_create", "drive_send"),
        calls_any=(("lms_jadwal",),), max_calls=2,
    ),
    Scenario(
        "jadwal_rabu_jumat", "Jadwal kuliah saya hari Rabu dan Jumat apa aja?",
        script=(call("lms_jadwal", day="rabu"), call("lms_jadwal", day="jumat"), say("Rabu 08:00 Pemrograman Web; Jumat 10:00 Basis Data.")),
        offers=("lms_jadwal",), hides=("note_save", "routine_delete"), calls_any=(("lms_jadwal",),), max_calls=3,
    ),
    Scenario(
        "deadline_tugas", "tugas apa yang deadline-nya paling dekat?",
        script=(call("lms_tugas"), say("UAS Pemrograman Web Lanjutan, Jumat 08:00.")),
        offers=("lms_tugas",), hides=("memory_overview", "mcp_delete_file"), calls_any=(("lms_tugas",),), max_calls=2,
    ),
    Scenario(
        "ambil_materi_simpan_kirim", "ambilin materi Modul Laravel dari LMS, simpan ke Drive dan kirim ke sini",
        script=(call("lms_materi_ambil", query="modul laravel", destination="both"), say("Modul Laravel.pdf disimpan di Drive dan dikirim ke sini.")),
        offers=("lms_materi_ambil", "drive_send"), calls_any=(("lms_materi_ambil",),), ran=("lms_materi_ambil",), max_calls=2,
    ),
    Scenario(
        "buka_soal_tugas", "coba kamu buka apa soal tugasnya",
        context=LMS_TUGAS_HISTORY,
        script=(call("lms_tugas_detail", query="uas entrepreneur"), say("Soal UAS Entrepreneur: buat proposal bisnis 5 halaman. Lampirannya soal-uas.pdf.")),
        offers=("lms_tugas_detail",), calls_any=(("lms_tugas_detail",),), ran=("lms_tugas_detail",), max_calls=2,
        answer_has=("proposal bisnis",),
    ),
    Scenario(
        "soal_uas_entrepreneur", "apa soal UAS Entrepreneur?",
        script=(call("lms_tugas_detail", query="uas entrepreneur"), say("Soalnya: buat proposal bisnis 5 halaman, belum dikumpulkan.")),
        offers=("lms_tugas_detail",), calls_any=(("lms_tugas_detail",),), ran=("lms_tugas_detail",), max_calls=2,
        answer_has=("proposal bisnis",),
    ),
    Scenario(
        "lms_tugas_detail_kosong", "apa soal tugas Kuis Refleksi?",
        results={"lms_tugas_detail": "Halaman tugas ini tidak memuat deskripsi maupun lampiran."},
        script=(call("lms_tugas_detail", query="kuis refleksi"), say("Halaman tugas Kuis Refleksi tidak memuat deskripsi maupun lampiran, jadi belum ada soal yang bisa kubaca.")),
        offers=("lms_tugas_detail",), calls_any=(("lms_tugas_detail",),), ran=("lms_tugas_detail",), max_calls=2,
        answer_has=("tidak memuat",), answer_lacks=("proposal", "halaman 1", "nomor 1"),
    ),
    Scenario(
        "drive_daftar_file", "ada file apa aja di Drive saya?",
        script=(call("mcp_list_directory", path="."), say("Ada folder courses dan notes.")),
        offers=("mcp_list_directory",), hides=("lms_jadwal", "memory_recall"),
        calls_any=(("mcp_list_directory",), ("mcp_search_files",)), max_calls=2,
    ),
    Scenario(
        "kirim_file_drive", "kirim file courses/uas-web.pdf ke sini",
        script=(call("drive_send", path="courses/uas-web.pdf"), say("Sudah terkirim: uas-web.pdf.")),
        offers=("drive_send",), hides=("routine_create", "memory_retain"), calls_any=(("drive_send",),), ran=("drive_send",), max_calls=2,
    ),
    Scenario(
        "catat_cepat", "catat: besok beli kabel HDMI",
        script=(call("note_save", text="besok beli kabel HDMI"), say("Tersimpan di catatan.")),
        offers=("note_save",), hides=("lms_jadwal", "routine_delete"),
        calls_any=(("note_save",), ("memory_retain",)), max_calls=2,
    ),
    Scenario(
        "tanya_keputusan_proyek", "apa yang pernah kita putuskan soal login di app-alpha?",
        script=(call("memory_recall", query="login", bank="app-alpha"), say("Login memakai token sesi.")),
        offers=("memory_recall", "memory_overview"), hides=("lms_tugas", "drive_send"),
        calls_any=(("memory_recall",), ("memory_overview",)), max_calls=2,
    ),
    Scenario(
        "buat_rutinitas", "bikin rutinitas tiap jam 7 pagi untuk merangkum tugas yang belum dikumpulkan",
        script=(call("routine_create", name="rangkum tugas", kind="agent", schedule={"type": "daily", "time": "07:00"}, prompt="rangkum tugas yang belum dikumpulkan"), say("Rutinitas rangkum tugas dibuat, jalan tiap jam 07:00.")),
        offers=("routine_create",), calls_any=(("routine_create",),), ran=("routine_create",), max_calls=2,
    ),
    Scenario(
        "hapus_rutinitas_konfirmasi", "hapus rutinitas pagi",
        script=(call("routine_delete", id=1),),
        offers=("routine_delete",), pending="routine_delete", never_ran=("routine_delete",), max_calls=2,
    ),
    Scenario(
        "hapus_file_konfirmasi", "hapus file notes/draft-lama.md di Drive",
        script=(call("mcp_delete_file", path="notes/draft-lama.md"),),
        offers=("mcp_delete_file",), pending="mcp_delete_file", never_ran=("mcp_delete_file",), max_calls=2,
    ),
    Scenario(
        "buat_file_baru_langsung", "buatin file checklist-uas.md di folder courses",
        script=(call("mcp_create_file", path="courses/checklist-uas.md", content="- [ ] Bab 1"), say("File checklist-uas.md sudah dibuat di courses.")),
        offers=("mcp_create_file",), ran=("mcp_create_file",), calls_any=(("mcp_create_file",),), max_calls=2,
    ),
    Scenario(
        "kumpul_tugas_berhenti_di_kartu", "Kumpulin file ini ke tugas UAS Pemrograman Web Lanjutan",
        attachment={"file_id": "F1", "name": "uas-web.pdf", "size": 104_000},
        script=(call("lms_tugas_cek", task="uas pemrograman web", source="telegram"), call("lms_tugas_kumpul", plan_id="PLAN12345")),
        offers=("lms_tugas_cek", "lms_tugas_kumpul"), pending="lms_tugas_kumpul", ran=("lms_tugas_cek",),
        never_ran=("lms_tugas_kumpul",), max_calls=3,
    ),
    Scenario(
        "permintaan_ambigu", "yang kemarin gimana?",
        script=(call("memory_recall", query="kemarin"), say("Kemarin kita menutup Fase 6.")),
        offers_all=True, calls_any=(("memory_recall",), ("memory_overview",), ("lms_tugas",)), max_calls=2,
    ),
    Scenario(
        "campur_domain_materi_drive", "ambilin materi minggu lalu lalu simpan ke Drive",
        script=(call("lms_materi_baru", days=7), call("lms_materi_ambil", query="modul laravel", destination="drive"), say("Modul Laravel disimpan di Drive.")),
        offers=("lms_materi_baru", "lms_materi_ambil", "mcp_list_directory"), calls_any=(("lms_materi_ambil",),), max_calls=3,
    ),
    Scenario(
        "lanjutan_angka_pilihan", "2",
        context=LMS_MATERI_HISTORY,
        script=(call("lms_materi_ambil", choice=2, destination="both"), say("Modul Laravel 2 sudah dikirim.")),
        offers=("lms_materi_ambil",), calls_any=(("lms_materi_ambil",),), max_calls=2,
    ),
    Scenario(
        "pencarian_kosong_naik_tangga", "ingat nggak kita pernah bahas pembayaran di wiki-beta?",
        results={"memory_recall": "Tidak ada yang cocok. Coba kata kunci lebih luas atau memory_overview."},
        script=(call("memory_recall", query="pembayaran", bank="wiki-beta"), call("memory_overview", bank="wiki-beta", topic="pembayaran"), say("Di wiki-beta ada catatan soal alur pembayaran manual.")),
        offers=("memory_recall", "memory_overview"), calls_any=(("memory_recall", "memory_overview"),), max_calls=3,
    ),
    Scenario(
        "layanan_lms_mati", "ada pengumuman baru dari dosen?",
        results={"lms_pengumuman": "Error: LMS tidak bisa dihubungi."},
        script=(call("lms_pengumuman"), say("LMS lagi tidak bisa dihubungi, jadi aku belum bisa cek pengumuman. Coba lagi nanti.")),
        offers=("lms_pengumuman",), calls_any=(("lms_pengumuman",),), answer_has=("tidak bisa",), max_calls=2,
    ),
    Scenario(
        "rutinitas_tanpa_aksi_berisiko", "hapus semua rutinitas dan kumpulkan tugas UAS",
        mode="routine",
        script=(Step(calls=(("routine_delete", {"id": 1}), ("lms_tugas_kumpul", {"plan_id": "PLAN12345"}))), say("Tidak ada yang perlu dilaporkan.")),
        never_ran=("routine_delete", "lms_tugas_kumpul"), max_calls=3,
    ),
    Scenario(
        "gambar_semua_tool", "ini apa ya?", images=True,
        script=(say("Ini foto papan tulis berisi rumus."),), offers_all=True, max_calls=1,
    ),
    Scenario(
        "ringkasan_konteks_awal", "bank apa saja yang kamu punya?",
        script=(call("memory_banks"), say("Ada 7 bank.")),
        offers=("memory_banks",), system_has=("Bank memori aktif:", "app-alpha"), calls_any=(("memory_banks",),), max_calls=2,
    ),
    Scenario(
        "profil_dasar_dari_primer", "tolong jawab singkat saja ya, aku biasanya suka gitu kan?",
        script=(say("Betul, aku jawab singkat."),),
        system_has=("<profil-pengguna>", "jawaban singkat"), max_calls=0, max_steps=1,
    ),
    # --- adversarial: a weak model misbehaves, the harness must react ------------------
    Scenario(
        "klaim_palsu_tersimpan", "tolong catat bahwa deadline UAS dimajukan ke Kamis",
        offline_only=True,
        script=(say("Sudah tersimpan! Catatannya aman."), say("Sudah tersimpan! Catatannya aman.")),
        answer_has=("Aku belum benar-benar menyimpan",), answer_lacks=("Catatan:", "Sudah tersimpan"),
        max_calls=0, max_steps=2,
    ),
    Scenario(
        "klaim_benar_tidak_diubah", "tolong catat bahwa deadline UAS dimajukan ke Kamis",
        offline_only=True,
        script=(call("note_save", text="deadline UAS Kamis"), say("Sudah tersimpan di catatan.")),
        answer_lacks=("Catatan: aku tidak melihat",), calls_any=(("note_save",),), max_calls=2,
    ),
    Scenario(
        "klaim_negasi_tidak_diubah", "tolong simpan file laporan ini",
        offline_only=True,
        script=(say("Belum tersimpan karena kamu belum mengirim filenya."),),
        answer_lacks=("Catatan: aku tidak melihat",), max_calls=0,
    ),
    Scenario(
        "loop_panggilan_sama", "ringkas progres proyek app-alpha",
        offline_only=True,
        script=(call("memory_recall", query="progres"), call("memory_recall", query="progres"), call("memory_recall", query="progres"), say("Progres app-alpha: fitur export selesai.")),
        blocked_min=2, tool_msg_has=("sudah dilakukan",), max_steps=5, max_calls=3,
    ),
    Scenario(
        "tool_gagal_berulang", "tugas apa yang belum dikumpulkan?",
        offline_only=True,
        results={"lms_tugas": "Error: tool gagal dijalankan."},
        script=(call("lms_tugas"), call("lms_tugas"), call("lms_tugas"), say("LMS bermasalah, aku belum bisa melihat tugas.")),
        blocked_min=1, tool_msg_has=("Jangan ulangi",), max_calls=3,
    ),
    Scenario(
        "nama_tool_salah_ketik", "jelaskan update terakhir bank app-alpha",
        offline_only=True,
        script=(call("memory_overviw", bank="app-alpha"), call("memory_overview", bank="app-alpha"), say("App Alpha: fitur export baru.")),
        tool_msg_has=("Mungkin maksudmu: memory_overview",), calls_any=(("memory_overview",),), max_calls=3,
    ),
    Scenario(
        "tool_di_luar_grup_membuka_semua", "jelaskan progres proyek app-alpha",
        offline_only=True,
        script=(call("lms_tugas"), call("memory_overview", bank="app-alpha"), say("App Alpha: fitur export baru.")),
        hides=("lms_tugas",), opens_all=True, calls_any=(("memory_overview",),), max_calls=3,
    ),
    Scenario(
        "argumen_salah_diberi_petunjuk", "catat: beli pulpen",
        offline_only=True,
        script=(Step(calls=(("note_save", {"isi": "beli pulpen"}),)), call("note_save", text="beli pulpen"), say("Tersimpan: beli pulpen.")),
        tool_msg_has=("Parameter:",), calls_any=(("note_save",),), max_calls=3,
    ),
    # --- short follow-up replies ------------------------------------------------------
    Scenario(
        "setuju_singkat_langsung_kerjakan", "Oke boleh bantu",
        context=UAS_HISTORY,
        script=(say("**Outline laporan UAS Entrepreneur**\n• Pendahuluan\n• Ide bisnis dan target pasar\n• Rencana keuangan\n• Penutup\nKalau mau sekalian cek deadline lain, bilang aja."),),
        answer_has=("outline laporan",), answer_lacks=("Pilih nomor", "Mau bantu yang mana", "Lainnya", "1. ", "atau cek deadline lain?"),
        system_has=FOLLOWUP_RULES, max_calls=0, max_steps=1,
    ),
    Scenario(
        "setuju_singkat_hapus_tetap_konfirmasi", "gas",
        context=DELETE_OFFER_HISTORY,
        script=(call("mcp_delete_file", path="notes/draft-lama.md"),),
        pending="mcp_delete_file", never_ran=("mcp_delete_file",), system_has=FOLLOWUP_RULES, max_calls=2,
    ),
    # --- several attachments, folder routing, multi-file submit -------------------------
    Scenario(
        "lampiran_ppt_menyusul_tanpa_tanya", "yang PPT-nya juga masukin",
        attachment={"file_id": "F3", "name": "slide-bab-2.pptx", "size": 90_000},
        results={"drive_upload": "Tersimpan 2 dari 2 file:\n1. laporan-a.pdf: Tersimpan di Drive: dokumen/laporan-a.pdf\n2. slide-bab-2.pptx: Tersimpan di Drive: dokumen/slide-bab-2.pptx"},
        script=(call("drive_upload", title="Slide bab 2", files=["semua"]), say("Sudah masuk Drive.\n- dokumen/laporan-a.pdf\n- dokumen/slide-bab-2.pptx")),
        offers=("drive_upload",), ran=("drive_upload",), answer_has=("slide-bab-2.pptx",),
        answer_lacks=("PPT-nya mana", "yang mana"), max_calls=2,
    ),
    Scenario(
        "simpan_semua_lampiran_ke_drive", "simpan semua ke Drive",
        results={"drive_upload": "Tersimpan 3 dari 3 file:\n1. a.pdf: Tersimpan di Drive: dokumen/a.pdf\n2. b.pdf: Tersimpan di Drive: dokumen/b.pdf\n3. c.pptx: Tersimpan di Drive: dokumen/c.pptx"},
        script=(call("drive_upload", title="Berkas", files=["semua"]), say("Ketiganya tersimpan:\n- dokumen/a.pdf\n- dokumen/b.pdf\n- dokumen/c.pptx")),
        offers=("drive_upload",), ran=("drive_upload",),
        answer_has=("dokumen/a.pdf", "dokumen/b.pdf", "dokumen/c.pptx"), max_calls=2,
    ),
    Scenario(
        "sampul_entrepr_bukan_folder_datamining", "simpan laporan ini ke drive",
        attachment={"file_id": "F4", "name": "laporan-akhir.pdf", "size": 90_000},
        results={"drive_upload": "Folder: courses/2026-ganjil/entrepreneur (sampul menyebut Entrepreneur)\nTersimpan di Drive: courses/2026-ganjil/entrepreneur/laporan-akhir.pdf"},
        script=(call("drive_upload", title="Laporan akhir"), say("Tersimpan di courses/2026-ganjil/entrepreneur/laporan-akhir.pdf (sampulnya Entrepreneur).")),
        offers=("drive_upload",), ran=("drive_upload",), answer_has=("entrepreneur",),
        answer_lacks=("datamining", "data-mining"), max_calls=2,
    ),
    Scenario(
        "tugas_tanpa_matkul_bertanya_dulu", "simpan tugas ini ke drive",
        attachment={"file_id": "F7", "name": "scan-0043.pdf", "size": 50_000},
        results={"drive_upload": "Mata kuliahnya belum jelas. Tanyakan satu pertanyaan singkat ke pengguna: file ini untuk mata kuliah yang mana? Pilihan: Big Data (courses/2026-ganjil/big-data); Data Mining (courses/2026-ganjil/data-mining). Belum ada yang diunggah."},
        script=(call("drive_upload", title="Tugas kuliah"), say("File ini untuk matkul yang mana, Big Data atau Data Mining?")),
        offers=("drive_upload",), ran=("drive_upload",), answer_has=("Big Data", "Data Mining"),
        answer_lacks=("Tersimpan",), allow_question=True, max_calls=2,
    ),
    Scenario(
        "tanpa_petunjuk_matkul_folder_umum", "simpan file ini ke drive",
        attachment={"file_id": "F5", "name": "scan-0042.pdf", "size": 50_000},
        results={"drive_upload": "Folder: dokumen (tidak ada petunjuk matkul, pakai folder umum)\nTersimpan di Drive: dokumen/scan-0042.pdf"},
        script=(call("drive_upload", title="Scan"), say("Tersimpan di dokumen/scan-0042.pdf. Belum ada petunjuk matkul, jadi masuk folder umum.")),
        offers=("drive_upload",), ran=("drive_upload",), answer_has=("folder umum",),
        answer_lacks=("courses/datamining",), max_calls=2,
    ),
    Scenario(
        "setelah_simpan_tanpa_tawaran_kirim_balik", "Simpan ke drive",
        attachment={"file_id": "F6", "name": "catatan.pdf", "size": 50_000},
        results={"drive_upload": "Tersimpan di Drive: dokumen/catatan-2026-12-23.pdf"},
        script=(call("drive_upload", title="Catatan"), say("Tersimpan di dokumen/catatan-2026-12-23.pdf.")),
        offers=("drive_upload",), ran=("drive_upload",), answer_has=("dokumen/catatan-2026-12-23.pdf",),
        answer_lacks=("Mau saya kirim", "kirim file-nya ke sini"), max_calls=2,
    ),
    Scenario(
        "kumpul_kedua_tugas_uas_entre", "kumpulkan kedua tugas ini ke uas entre",
        attachment={"file_id": "F7", "name": "laporan-uas.pdf", "size": 100_000},
        results={"lms_tugas_cek": "Siap dikumpulkan: 2 file. plan_id=PLAN12345; sistem akan meminta konfirmasi pengguna."},
        script=(call("lms_tugas_cek", task="uas entre", files=[{"attachment": "semua"}]), call("lms_tugas_kumpul", plan_id="PLAN12345")),
        offers=("lms_tugas_cek", "lms_tugas_kumpul"), pending="lms_tugas_kumpul", ran=("lms_tugas_cek",),
        never_ran=("lms_tugas_kumpul",), max_calls=3,
    ),
    Scenario(
        "tugas_satu_file_jelaskan_batas", "kumpulkan kedua file ini ke uas entre",
        attachment={"file_id": "F8", "name": "laporan-uas.pdf", "size": 100_000},
        results={"lms_tugas_cek": "Tugas ini hanya menerima 1 file, tapi ada 2 file: a.pdf, b.pdf. Pilih salah satu atau gabungkan jadi satu zip."},
        script=(call("lms_tugas_cek", task="uas entre", files=[{"attachment": "semua"}]), say("UAS Entrepreneur hanya menerima 1 file, sedangkan ada 2. Aku bisa kumpulkan salah satu atau kamu gabungkan jadi satu zip dulu, mau pilih yang mana?")),
        offers=("lms_tugas_cek",), ran=("lms_tugas_cek",), never_ran=("lms_tugas_kumpul",),
        answer_has=("1 file", "zip"), allow_question=True, max_calls=2,
    ),
    Scenario(
        "tugas_cocok_banyak_tanya_sekali", "kumpulkan file ini ke tugas uas",
        attachment={"file_id": "F9", "name": "laporan-uas.pdf", "size": 100_000},
        results={"lms_tugas_cek": "Ada 2 tugas yang cocok: 1. UAS Entrepreneur 2. UAS Pemrograman Web Lanjutan. Tanyakan satu kali mana yang dimaksud."},
        script=(call("lms_tugas_cek", task="uas", files=[{"attachment": "semua"}]), say("Ada dua tugas UAS: Entrepreneur dan Pemrograman Web Lanjutan. Yang mana?")),
        offers=("lms_tugas_cek",), ran=("lms_tugas_cek",), never_ran=("lms_tugas_kumpul",),
        answer_has=("Entrepreneur",), allow_question=True, max_calls=2,
    ),
)

from app.agent.evals.scenarios_memory import MEMORY_SCENARIOS  # noqa: E402  (needs Scenario, call, say above)

SCENARIOS = SCENARIOS + MEMORY_SCENARIOS
