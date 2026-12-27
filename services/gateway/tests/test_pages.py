from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from starlette.responses import HTMLResponse

from gateway.oauth import pages
from gateway.static_routes import FILES


def _text(self) -> str:
    return self.body.decode()


HTMLResponse.text = property(_text)  # type: ignore[attr-defined]

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "forms_golden.json").read_text())
STATIC = Path(__file__).parent.parent / "gateway" / "static"
CSP_BASE = ("default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self'; base-uri 'none'; "
            "form-action {fa}; frame-ancestors 'none'")
REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"
FIELDS = {e[2]: e[3] for e in GOLDEN["consent_cimd"][0]["elements"] if e[2] not in ("csrf", "action")}


class Forms(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.forms.append({"action": a.get("action"), "method": a.get("method"), "elements": []})
        elif tag in ("input", "button") and self.forms:
            self.forms[-1]["elements"].append([tag, a.get("type"), a.get("name"), a.get("value"), a.get("id")])


def forms(html: str) -> list[dict]:
    p = Forms()
    p.feed(html)
    return p.forms


def norm(fs: list[dict], dynamic: str = "") -> list[dict]:
    out = json.loads(json.dumps(fs))
    for f in out:
        for e in f["elements"]:
            if e[2] == "csrf":
                e[3] = "<csrf>"
            if dynamic and e[2] == "client_id":
                e[3] = "<dcr_client_id>"
    return out


def consent(kind="cimd", name="ChatGPT", redirect=REDIRECT, scope="mcp", client_id="https://chatgpt.com/oauth/client.json"):
    fields = {**FIELDS, "client_id": client_id, "redirect_uri": redirect, "scope": scope}
    if kind == "cimd":
        host, details = "chatgpt.com", [("ID klien", client_id)]
        origin = host
    else:
        host, origin, details = None, "klien terdaftar (DCR), nama tidak terverifikasi", [
            ("ID klien", "abcd1234..."), ("Terdaftar", "2026-01-01 00:00 UTC")]
    return pages.consent_page(fields, "tok", name, origin, redirect, "https://mcp.example.com/mcp", scope, details,
                              kind=kind, verified_host=host)


def test_golden_login_and_error_forms() -> None:
    fields = {k: v for k, v in FIELDS.items()}
    fields["client_id"] = "dcr-id"
    r = pages.login_page(fields, "tok")
    assert norm(forms(r.text), "dcr") == GOLDEN["login"]
    r = pages.login_page(fields, "tok", "Kata sandi salah.", 401)
    assert norm(forms(r.text), "dcr") == GOLDEN["login_error"]
    assert forms(pages.error_page("x").text) == GOLDEN["error"] == []


@pytest.mark.parametrize("kind,key", [("cimd", "consent_cimd"), ("dcr", "consent_dcr")])
def test_golden_consent_forms(kind: str, key: str) -> None:
    r = consent(kind, client_id="https://chatgpt.com/oauth/client.json" if kind == "cimd" else "dcr-id")
    assert norm(forms(r.text), "dcr" if kind == "dcr" else "") == GOLDEN[key]


def test_login_label_autocomplete_alert() -> None:
    r = pages.login_page(FIELDS, "tok", "Kata sandi salah.", 401)
    assert r.status_code == 401
    assert '<label class="label" for="password">' in r.text and 'id="password"' in r.text
    assert 'autocomplete="current-password"' in r.text
    assert 'role="alert">Kata sandi salah.' in r.text
    assert 'role="alert"' not in pages.login_page(FIELDS, "tok").text
    assert pages.login_page(FIELDS, "tok", "x", 429).status_code == 429


def test_error_page() -> None:
    for status in (400, 413, 429, 503):
        r = pages.error_page("Pesan <b>", status)
        assert r.status_code == status
        assert "<h1>Permintaan tidak valid</h1>" in r.text
        assert "Pesan &lt;b&gt;" in r.text and "Mulai ulang dari aplikasi." in r.text
        assert CSP_BASE.format(fa="'self'") == r.headers["content-security-policy"]


def test_exact_csp_and_headers() -> None:
    login = pages.login_page(FIELDS, "tok")
    cons = consent()
    for r, fa in ((login, "'self'"), (cons, "'self' https://chatgpt.com")):
        assert r.headers["content-security-policy"] == CSP_BASE.format(fa=fa)
        assert r.headers["cache-control"] == "no-store"
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["referrer-policy"] == "no-referrer"


def all_pages():
    return [pages.login_page(FIELDS, "t", "e", 401), pages.error_page("m"), consent("cimd"), consent("dcr")]


def test_no_script_inline_style_handlers_or_external_hosts() -> None:
    for r in all_pages():
        h = r.text
        assert "<script" not in h.lower() and "<style" not in h.lower()
        assert not re.search(r"\son\w+\s*=", h) and " style=" not in h
        assert not re.search(r'(?:src|href)="(?:https?:)?//', h)
        assert 'lang="id"' in h and 'name="viewport"' in h and 'content="#141414"' in h
    css = (STATIC / "css" / "app.css").read_text()
    assert "http://" not in css and "https://" not in css and "@import" not in css


def test_asset_urls_exist() -> None:
    for r in all_pages():
        urls = re.findall(r'(?:src|href)="(/[^"]*)"', r.text)
        assert any("app.css" in u for u in urls)
        for u in urls:
            path = u.split("?")[0]
            rel = path.removeprefix("/static/").removeprefix("/")
            assert FILES.get(rel) is not None, u


def test_badge_and_warning_by_kind() -> None:
    cimd, dcr = consent("cimd").text, consent("dcr").text
    assert "Domain terverifikasi: chatgpt.com" in cimd
    assert "terverifikasi: " not in dcr and "notice" not in cimd
    assert "tidak terverifikasi" in dcr and 'role="note"' in dcr and "Anda sendiri yang memulai" in dcr
    assert "Terdaftar" in dcr


def test_rows_buttons_and_scopes() -> None:
    h = consent("cimd").text
    for label in ("Aplikasi", "Asal klien", "Redirect ke", "ID klien", "Sumber daya", "Izin"):
        assert f"<dt>{label}</dt>" in h
    assert 'class="btn btn-primary" type="submit" name="action" value="approve">Izinkan' in h
    assert 'class="btn btn-secondary" type="submit" name="action" value="deny">Tolak' in h
    assert "<code>mcp</code> Membaca dan menulis memori" in h
    odd = consent(scope="mcp <x>").text
    assert "<code>&lt;x&gt;</code></li>" in odd


@pytest.mark.parametrize("uri", ["http://localhost:8123/cb", "http://127.0.0.1:9/cb", "http://[::1]:9/cb"])
def test_localhost_note(uri: str) -> None:
    assert "aplikasi di perangkat ini" in consent(redirect=uri).text
    assert "aplikasi di perangkat ini" not in consent().text


HOSTILE = ['<script>alert(1)</script>', '"><img src=x onerror=alert(1)>', "a\u202eb\x00\x07c", "'; DROP", "x" * 5000]


@pytest.mark.parametrize("name", HOSTILE)
def test_hostile_names_escaped(name: str) -> None:
    for kind in ("cimd", "dcr"):
        h = consent(kind, name=name).text
        assert "<script>" not in h and "<img" not in h.replace('<img src="/static', "")
        assert 'onerror=alert(1)>' not in h or "&gt;" in h
        assert not re.search(r"<[^>]*\sonerror=", h)


def test_hostile_host_and_message_escaped() -> None:
    r = pages.consent_page(FIELDS, "t", "n", "o", REDIRECT, "<r>", "mcp", [("ID klien", "<i>")],
                           kind="cimd", verified_host='"><script>x</script>')
    assert "<script>x" not in r.text and "&lt;script&gt;" in r.text
    assert "<script" not in pages.error_page("<script>").text


def test_avatar_initials_deterministic() -> None:
    assert '<span class="avatar" aria-hidden="true">CG</span>' in consent(name="Chat GPT").text
    assert ">?</span>" in consent(name="<>").text
