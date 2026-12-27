from app.uploads.intent import is_upload_intent
from app.uploads.recent import RecentAttachments


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def put(r, chat, fid="f"):
    return r.put(chat, file_id=fid, kind="photo", snippet="s" * 1000, caption="c")


def test_ttl_and_one_per_chat():
    c = Clock()
    r = RecentAttachments(60, clock=c)
    put(r, 1, "a")
    put(r, 1, "b")
    assert r.get(1).file_id == "b" and len(r) == 1
    c.t = 59
    assert r.get(1) is not None
    c.t = 61
    assert r.get(1) is None and len(r) == 0


def test_cap_and_snippet_limit():
    c = Clock()
    r = RecentAttachments(600, clock=c, max_chats=3)
    for i in range(5):
        put(r, i, str(i))
    assert len(r) == 3 and r.get(0) is None and r.get(4) is not None
    assert len(r.get(4).snippet) == 400


def test_set_snippet_requires_same_file():
    r = RecentAttachments(60, clock=Clock())
    put(r, 1, "a")
    r.set_snippet(1, "zzz", "nope")
    r.set_snippet(1, "a", "yes")
    assert r.get(1).snippet == "yes"


def test_intent_matches_follow_up_phrases():
    for t in ["simpan foto tadi ke Drive folder courses", "up ke drive", "upload file itu ke folder dokumen",
              "tolong unggah pdf tadi", "simpan ke drive courses"]:
        assert is_upload_intent(t), t


def test_intent_ignores_ordinary_text():
    for t in ["", "jadwal kuliah besok apa", "catat: beli susu", "jawabannya B", "ingatkan aku jam 5",
              "x" * 1000 + " simpan ke drive"]:
        assert not is_upload_intent(t), t
