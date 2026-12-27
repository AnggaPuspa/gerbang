"""Stage 2: live tools exposed by LMS_TOOL_ALLOWLIST, with the live bucket and nothing extra."""
from __future__ import annotations

from typing import Any

from tests.drive_helpers import body_of, rig, rig_factory, rpc_call, rpc_list  # noqa: F401  (fixtures)

STAGE2 = ["lms_jadwal", "lms_tugas", "lms_cari_materi", "lms_status", "lms_tugas_detail", "lms_baca_materi",
          "lms_materi_baru", "lms_pengumuman", "lms_quiz"]
LIVE = ["lms_tugas_detail", "lms_baca_materi", "lms_materi_baru", "lms_pengumuman", "lms_quiz", "lms_nilai"]
OFFERED = [*STAGE2, "lms_nilai", "lms_tugas_kumpul", "write_file"]


def stage2_rig(rig_factory: Any, **env: str) -> Any:
    rig = rig_factory(LMS_TOOL_ALLOWLIST=",".join(STAGE2), **env)
    rig.drive.pages = [OFFERED]
    return rig


async def test_stage2_allowlist_exposes_exactly_the_listed_tools(rig_factory: Any) -> None:
    rig = stage2_rig(rig_factory)
    tools = body_of(await rig.rpc(rpc_list()))["result"]["tools"]
    lms = [t for t in tools if t["name"].startswith("lms_")]
    assert [t["name"] for t in lms] == sorted(STAGE2)
    assert "lms_nilai" not in {t["name"] for t in tools} and "write_file" not in {t["name"] for t in tools}
    for t in lms:
        assert t["annotations"]["readOnlyHint"] is True
        assert t["annotations"].get("openWorldHint", False) is (t["name"] in LIVE)
    for name in ("lms_nilai", "lms_tugas_kumpul", "write_file"):
        out = (await rig.rpc(rpc_call(name))).json()
        assert out["error"]["code"] == -32602
    assert rig.drive.tool_calls() == []


async def test_live_tools_use_the_live_bucket(rig_factory: Any) -> None:
    rig = stage2_rig(rig_factory)
    for i in range(10):
        assert (await rig.rpc(rpc_call("lms_quiz", i))).json()["result"]["isError"] is False
    assert (await rig.rpc(rpc_call("lms_quiz", 99))).json()["result"]["isError"] is True
    assert (await rig.rpc(rpc_call("lms_status", 100))).json()["result"]["isError"] is False
    assert len(rig.drive.tool_calls()) == 11


async def test_defaults_stay_snapshot_only(rig: Any) -> None:
    rig.drive.pages = [OFFERED]
    names = [t["name"] for t in body_of(await rig.rpc(rpc_list()))["result"]["tools"]]
    assert [n for n in names if n.startswith("lms_")] == sorted(["lms_jadwal", "lms_tugas", "lms_cari_materi",
                                                                  "lms_status"])
