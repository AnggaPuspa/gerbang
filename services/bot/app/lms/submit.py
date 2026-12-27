"""Safe assignment submission to Moodle: rules, pre-checks and the upload flow.

Pure functions parse the assignment definition and submission status and decide
whether a submission is allowed. ``perform_submit`` runs the Moodle flow
(draft upload, save, optional final submit) and then re-reads the status, so
success is only reported when the LMS itself confirms it.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, BinaryIO, Callable

from app.lms.client import LmsApiError, LmsError
from app.lms.format import LOCAL_TZ
from app.tz import tz_label

STEP_UPLOAD = "unggah_draft"
STEP_SAVE = "simpan_pengumpulan"
STEP_FINAL = "kirim_final"
STEP_VERIFY = "verifikasi_status"
FORMAT_HTML = 1  # Moodle FORMAT_HTML
_URL = re.compile(r"\w+://\S+|\bwww\.\S+", re.IGNORECASE)
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")

FILETYPE_GROUPS: dict[str, tuple[str, ...]] = {
    "document": (".doc", ".docx", ".pdf", ".odt", ".rtf", ".txt", ".md"),
    "spreadsheet": (".xls", ".xlsx", ".csv", ".ods"),
    "presentation": (".ppt", ".pptx", ".odp", ".pdf"),
    "image": (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"),
    "web_image": (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"),
    "archive": (".zip", ".rar", ".7z", ".tar", ".gz"),
    "text": (".txt", ".md", ".csv", ".html", ".json"),
    "html": (".html", ".htm"),
    "audio": (".mp3", ".wav", ".ogg", ".m4a"),
    "video": (".mp4", ".mov", ".avi", ".mkv", ".webm"),
    "source": (".py", ".java", ".js", ".php", ".c", ".cpp", ".cs", ".sql", ".html", ".css"),
}


@dataclass(frozen=True)
class AssignRules:
    id: int
    course_id: int
    name: str
    due_ts: int = 0
    cutoff_ts: int = 0
    allow_from_ts: int = 0
    no_submissions: bool = False
    file_enabled: bool = False
    text_enabled: bool = False
    max_files: int = 1
    max_bytes: int = 0  # 0 = unknown / site limit
    types: tuple[str, ...] = ()  # allowed extensions; empty = any
    types_unknown: bool = False  # filetypeslist had tokens we cannot map
    needs_final: bool = False  # "submissiondrafts": a separate final step is required


@dataclass(frozen=True)
class SubmissionState:
    status: str = "new"  # new | draft | submitted | reopened
    locked: bool = False
    can_edit: bool = True
    submissions_enabled: bool = True
    modified_ts: int = 0
    files: tuple[tuple[str, int], ...] = ()
    text_len: int = 0
    text: str = ""  # existing online text, as returned by Moodle (formatted)
    text_format: int = 1
    text_embedded: bool = False  # the online text embeds Moodle files (images, media)


@dataclass(frozen=True)
class SubmitSource:
    kind: str  # "file" | "text"
    file_name: str = ""
    file_size: int = 0
    text: str = ""
    files: tuple[tuple[str, int], ...] = ()  # several files: (name, size); empty = file_name/file_size

    def file_list(self) -> tuple[tuple[str, int], ...]:
        if self.kind != "file":
            return ()
        return self.files or ((self.file_name, self.file_size),)


@dataclass
class SubmitResult:
    ok: bool
    message: str
    state: SubmissionState | None = None
    details: list[str] = field(default_factory=list)
    step: str = ""  # failed step: unggah_draft | simpan_pengumpulan | kirim_final | verifikasi_status


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes")
    return bool(value)


def parse_filetypes(raw: str) -> tuple[tuple[str, ...], bool]:
    """Return (extensions, unknown). Empty or ``*`` means any type."""
    exts: list[str] = []
    unknown = False
    for token in (raw or "").replace(";", ",").replace(" ", ",").split(","):
        token = token.strip().lower()
        if not token or token == "*":
            continue
        if token.startswith("."):
            exts.append(token)
        elif token in FILETYPE_GROUPS:
            exts.extend(FILETYPE_GROUPS[token])
        else:
            unknown = True  # a mimetype or a custom group we cannot verify
    if unknown and not exts:
        return (), True
    return tuple(dict.fromkeys(exts)), unknown


def parse_rules(item: dict[str, Any]) -> AssignRules:
    """Build rules from one ``mod_assign_get_assignments`` assignment dict."""
    configs: dict[tuple[str, str, str], str] = {}
    for c in item.get("configs") or []:
        if isinstance(c, dict):
            configs[(str(c.get("subtype")), str(c.get("plugin")), str(c.get("name")))] = str(
                c.get("value") or ""
            )

    def cfg(plugin: str, name: str) -> str:
        return configs.get(("assignsubmission", plugin, name), "")

    types, unknown = parse_filetypes(cfg("file", "filetypeslist"))
    return AssignRules(
        id=_int(item.get("id")),
        course_id=_int(item.get("course")),
        name=str(item.get("name") or ""),
        due_ts=_int(item.get("duedate")),
        cutoff_ts=_int(item.get("cutoffdate")),
        allow_from_ts=_int(item.get("allowsubmissionsfromdate")),
        no_submissions=_bool(item.get("nosubmissions")),
        file_enabled=_bool(cfg("file", "enabled")),
        text_enabled=_bool(cfg("onlinetext", "enabled")),
        max_files=max(_int(cfg("file", "maxfilesubmissions")), 1),
        max_bytes=_int(cfg("file", "maxsubmissionsizebytes")),
        types=types,
        types_unknown=unknown,
        needs_final=_bool(item.get("submissiondrafts")),
    )


def parse_state(payload: dict[str, Any]) -> SubmissionState:
    """Tolerant parse of ``mod_assign_get_submission_status``."""
    last = payload.get("lastattempt") if isinstance(payload.get("lastattempt"), dict) else {}
    sub = last.get("submission") if isinstance(last.get("submission"), dict) else {}
    files: list[tuple[str, int]] = []
    text_len = 0
    text = ""
    text_format = FORMAT_HTML
    for plugin in sub.get("plugins") or []:
        if not isinstance(plugin, dict):
            continue
        for area in plugin.get("fileareas") or []:
            for f in (area.get("files") if isinstance(area, dict) else None) or []:
                if isinstance(f, dict) and f.get("filename"):
                    files.append((str(f["filename"]), _int(f.get("filesize"))))
        for fld in plugin.get("editorfields") or []:
            if isinstance(fld, dict):
                text_len += len(str(fld.get("text") or ""))
                if plugin.get("type") == "onlinetext" and fld.get("name", "onlinetext") == "onlinetext":
                    text = str(fld.get("text") or "")
                    text_format = _int(fld.get("format")) if fld.get("format") is not None else FORMAT_HTML
    return SubmissionState(
        status=str(sub.get("status") or "new"),
        locked=_bool(last.get("locked")),
        can_edit=_bool(last.get("canedit", True)),
        submissions_enabled=_bool(last.get("submissionsenabled", True)),
        modified_ts=_int(sub.get("timemodified")),
        files=tuple(files),
        text_len=text_len,
        text=text,
        text_format=text_format,
        text_embedded="@@PLUGINFILE@@" in text or "pluginfile.php" in text,
    )


def _mb(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MB" if size >= 1024 * 1024 else f"{max(size // 1024, 1)} KB"


def check_submission(
    rules: AssignRules, state: SubmissionState, source: SubmitSource, now_ts: int
) -> list[str]:
    """Reasons that block this submission. Empty list means it is allowed."""
    out: list[str] = []
    if rules.no_submissions:
        out.append("Tugas ini tidak menerima pengumpulan online.")
    if not state.submissions_enabled:
        out.append("Pengumpulan untuk tugas ini sedang dinonaktifkan.")
    if state.locked:
        out.append("Tugas terkunci, pengumpulan tidak bisa diubah.")
    elif not state.can_edit:
        out.append("Pengumpulan tidak bisa diedit sekarang (sudah final atau ditutup).")
    if rules.allow_from_ts and now_ts < rules.allow_from_ts:
        out.append("Pengumpulan belum dibuka.")
    if rules.cutoff_ts and now_ts > rules.cutoff_ts:
        out.append("Batas akhir (cutoff) sudah lewat, pengumpulan ditutup.")
    if source.kind == "file":
        if not rules.file_enabled:
            out.append("Tugas ini tidak menerima file (hanya teks online).")
        else:
            out.extend(_check_files(rules, source.file_list()))
            if rules.text_enabled and state.text_embedded:
                out.append(
                    "Teks online yang sudah ada berisi gambar atau file tersemat. Menyimpan file "
                    "lewat bot bisa merusaknya, jadi tidak dilanjutkan. Kumpulkan file lewat LMS."
                )
    elif source.kind == "text":
        if not rules.text_enabled:
            out.append("Tugas ini tidak menerima teks online.")
        elif not source.text.strip():
            out.append("Teks jawaban kosong.")
    else:
        out.append("Sumber pengumpulan tidak dikenal.")
    return out


def _check_files(rules: AssignRules, files: tuple[tuple[str, int], ...]) -> list[str]:
    out: list[str] = []
    if len(files) > rules.max_files:
        out.append(
            f"Tugas ini hanya menerima {rules.max_files} file, tapi ada {len(files)} file."
        )
    names = [n.lower() for n, _ in files]
    if len(set(names)) != len(names):
        out.append("Ada dua file dengan nama yang sama. Ganti nama salah satunya.")
    for name, size in files:
        ext = os.path.splitext(name)[1].lower()
        if rules.types and ext not in rules.types:
            allowed = ", ".join(rules.types[:12])
            out.append(f"Tipe file {ext or '(tanpa ekstensi)'} ({name}) tidak diizinkan. Boleh: {allowed}.")
        if rules.max_bytes and size > rules.max_bytes:  # Moodle applies this limit per file
            out.append(f"Ukuran {name} ({_mb(size)}) melebihi batas tugas {_mb(rules.max_bytes)}.")
        if size <= 0:
            out.append(f"File kosong: {name}.")
    return out


def late_note(rules: AssignRules, now_ts: int) -> str:
    if rules.due_ts and now_ts > rules.due_ts:
        return "Lewat deadline, akan tercatat terlambat."
    return ""


def describe_state(state: SubmissionState) -> str:
    if state.status == "submitted":
        names = ", ".join(n for n, _ in state.files) or "teks online"
        return f"Sudah dikumpulkan ({names}). Pengumpulan baru akan menggantikannya."
    if state.status == "draft":
        return "Ada draft tersimpan. Pengumpulan baru akan menggantikannya."
    if state.status == "reopened":
        return "Pengumpulan dibuka kembali."
    return "Belum pernah mengumpulkan."


def fmt_ts(ts: int) -> str:
    from datetime import datetime

    return datetime.fromtimestamp(ts, LOCAL_TZ).strftime(f"%d/%m/%Y %H:%M {tz_label()}") if ts else "-"


def safe_detail(text: Any, limit: int = 160) -> str:
    """Moodle's own message made safe to show: no URLs, no control characters, short."""
    out = _CTRL.sub(" ", _URL.sub("", str(text or ""))).strip()
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "\u2026"


def _tag(exc: LmsError, step: str) -> LmsError:
    if not getattr(exc, "step", ""):
        exc.step = step  # type: ignore[attr-defined]
    return exc


async def perform_submit(
    client: Any,
    rules: AssignRules,
    source: SubmitSource,
    fh: BinaryIO | None = None,
    opener: Callable[[int], Awaitable[tuple[Any, str | None]]] | None = None,
    state: SubmissionState | None = None,
) -> SubmitResult:
    """Run the Moodle flow and verify the final state. Raises Lms* errors on transport failure.

    A raised ``LmsError`` carries a ``step`` attribute naming the step that failed.
    Several files: ``opener(i)`` returns (file object, error) for the i-th file; files are
    opened and closed one at a time and all go to the same draft itemid.

    ``mod_assign_save_submission`` runs ``save()`` of every enabled plugin, and the online
    text plugin fails with "Error writing to database" when ``onlinetext_editor`` is
    absent (null format into a NOT NULL column). So a file submission to an assignment
    with online text also sends that part, carrying the existing text back unchanged.
    """
    kept_text = False
    if source.kind == "file":
        if rules.text_enabled and state is not None and state.text_embedded:
            return SubmitResult(
                False,
                "Teks online yang sudah ada berisi file tersemat, jadi tidak ditimpa. "
                "Tidak ada yang diunggah.",
                step=STEP_SAVE,
            )
        itemid = 0
        try:
            if opener is not None:
                for i, (name, _size) in enumerate(source.file_list()):
                    handle, err = await opener(i)
                    if err:
                        return SubmitResult(False, err, step=STEP_UPLOAD)
                    try:
                        itemid = await client.upload_draft(handle, name or "file", itemid=itemid)
                    finally:
                        handle.close()
            else:
                assert fh is not None
                itemid = await client.upload_draft(fh, source.file_name or "file")
        except LmsError as exc:
            raise _tag(exc, STEP_UPLOAD)
        plugindata: dict[str, Any] = {"files_filemanager": itemid}
        if rules.text_enabled:
            try:
                existing = state.text if state is not None else ""
                fmt = state.text_format if state is not None and state.text else FORMAT_HTML
                kept_text = bool(existing.strip())
                editor_item = await _new_draft_itemid(client)
            except LmsError as exc:
                raise _tag(exc, STEP_SAVE)
            plugindata["onlinetext_editor"] = {"text": existing, "format": fmt, "itemid": editor_item}
    else:
        try:
            plugindata = {
                "onlinetext_editor": {
                    "text": source.text,
                    "format": FORMAT_HTML,
                    "itemid": await _new_draft_itemid(client),
                }
            }
        except LmsError as exc:
            raise _tag(exc, STEP_SAVE)
    try:
        warnings = await client.call_write(
            "mod_assign_save_submission", {"assignmentid": rules.id, "plugindata": plugindata}
        )
    except LmsError as exc:
        raise _tag(exc, STEP_SAVE)
    problems = _warning_messages(warnings)
    if problems:
        return SubmitResult(False, "LMS menolak penyimpanan: " + "; ".join(problems), step=STEP_SAVE)
    if rules.needs_final:
        try:
            warnings = await client.call_write(
                "mod_assign_submit_for_grading",
                {"assignmentid": rules.id, "acceptsubmissionstatement": 1},
            )
        except LmsError as exc:
            raise _tag(exc, STEP_FINAL)
        problems = _warning_messages(warnings)
        if problems:
            return SubmitResult(
                False, "LMS menolak pengiriman final: " + "; ".join(problems), step=STEP_FINAL
            )
    try:
        after = parse_state(await client.submission_status(rules.id))
    except LmsError as exc:
        raise _tag(exc, STEP_VERIFY)
    return verify_state(rules, source, after, kept_text=kept_text)


async def _new_draft_itemid(client: Any) -> int:
    draft = await client.call_write("core_files_get_unused_draft_itemid")
    item = draft.get("itemid") if isinstance(draft, dict) else None
    if not item:
        raise LmsApiError("nodraftitemid")
    return int(item)


def _warning_messages(payload: Any) -> list[str]:
    if not isinstance(payload, list):
        return []
    out = []
    for w in payload:
        if isinstance(w, dict):
            msg = str(w.get("message") or w.get("warningcode") or "").strip()
            if msg:
                out.append(safe_detail(msg, 200))
    return out


def verify_state(
    rules: AssignRules, source: SubmitSource, state: SubmissionState, kept_text: bool = False
) -> SubmitResult:
    """Success only when the LMS status shows the submission."""
    names = [n for n, _ in state.files]
    if source.kind == "file":
        recorded = all(
            any(n == want or n.endswith(want) for n in names) for want, _ in source.file_list()
        )
    else:
        recorded = state.text_len > 0
    if recorded and kept_text and state.text_len == 0:
        return SubmitResult(
            False,
            "File tercatat, tapi teks online yang sudah ada tidak terbaca lagi di LMS. "
            "Cek langsung di LMS.",
            state,
            step=STEP_VERIFY,
        )
    final_ok = (not rules.needs_final) or state.status == "submitted"
    stamp = fmt_ts(state.modified_ts)
    listing = f" File di LMS: {', '.join(names)}." if names else ""
    if recorded and final_ok:
        return SubmitResult(
            True,
            f"Tercatat di LMS: status {state.status}, waktu {stamp}.{listing}",
            state,
        )
    if recorded:
        return SubmitResult(
            False,
            f"Tersimpan sebagai {state.status} di LMS ({stamp}), tapi belum final."
            f"{listing} Buka LMS untuk menekan Kirim.",
            state,
            step=STEP_VERIFY,
        )
    return SubmitResult(
        False,
        f"Status LMS belum menunjukkan pengumpulanmu (status {state.status}).{listing} "
        "Cek langsung di LMS.",
        state,
        step=STEP_VERIFY,
    )
