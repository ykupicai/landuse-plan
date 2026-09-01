# -*- coding: utf-8 -*-
"""骨架端到端測試：確定性、checkpoint 續跑、路徑硬檢查。

這三件事是 ticket 01 要為下游 11 張票立下的紀律，不是功能。
"""
from __future__ import annotations

import json

import pytest

from landuse_plan.context import build_context
from landuse_plan.generate import generate
from landuse_plan.paths import DataPathError, load_data_paths
from landuse_plan.pipeline import plan_case
from landuse_plan.runstate import RunState
from landuse_plan.site import read_site, synthetic_square


# ---------------------------------------------------------------- 確定性


# 合成基地沒有周邊圖資，判讀量不到臨計畫道路段，而 ticket 06R 的生成器在
# **不知道出入口在哪時硬錯**（初版就是這樣產出無出入口的配置）。合成基地測試
# 因此必須**明白宣告**假設出入口方位；宣告會寫進方案 params 與 run_state，
# 並標明輸出不得送審。這不是逃生門的濫用，是把原本隱含的假設寫出來。
SYNTHETIC_ACCESS = {"assumed_access": "北"}


def test_generate為確定性():
    """同輸入同參數必得同輸出。ticket 06R 的參數掃描會繼承這條紀律。"""
    # 300×300 ＝ 9 公頃。★ 不用 1 公頃：那連十二點的最小面積門檻（3／5 公頃）
    # 都過不了，本來就不是本案型的合法基地，而 06R 的街廓目標面積檔位是
    # 0.7／1.1 公頃，在 1 公頃基地上切不出任何街廓（生成器會正確地硬錯）。
    site = synthetic_square(300)
    ctx = build_context(site)
    a = generate(site, ctx, dict(SYNTHETIC_ACCESS))
    b = generate(site, ctx, dict(SYNTHETIC_ACCESS))
    assert [p.use for p in a[0].parcels] == [p.use for p in b[0].parcels]
    assert [round(p.area_m2, 9) for p in a[0].parcels] == [
        round(p.area_m2, 9) for p in b[0].parcels
    ]


def test_合成基地面積正確():
    site = synthetic_square(100)
    assert site.area_m2 == pytest.approx(10_000.0)


def test_未支援的輸入必須明確拋錯():
    """不假裝支援。SHP/GPKG 已由 ticket 04 接上（見 test_site_and_context.py）；
    地號清冊 xlsx／DXF 是 ticket 05 的範圍，這裡仍應明確拋錯而非假裝支援。
    """
    with pytest.raises(NotImplementedError):
        read_site("some_roster.xlsx")
    with pytest.raises(NotImplementedError):
        read_site("some_drawing.dxf")


# ---------------------------------------------------------------- 脈絡誠實性


def test_context缺資料時不得給假預設():
    ctx = build_context(synthetic_square(100))
    assert ctx.slope_pct is None, "坡度不可預設為 0——那會讓下游安靜地走平地分支"
    assert ctx.zone_source == "未取得"
    assert ctx.notes, "缺什麼必須寫進 notes，讓使用者知道這次執行少了什麼"


# ---------------------------------------------------------------- 端到端與續跑


def test_端到端產出比較表與狀態檔(tmp_path):
    xlsx = plan_case(
        "synthetic:300", "骨架驗證", tmp_path, check_paths=False, substitute_land_area_m2=0.0,
        gen_params=dict(SYNTHETIC_ACCESS),
    )
    assert xlsx.exists()

    state_file = tmp_path / "run_state.json"
    assert state_file.exists()
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["completed"] == [
        "read_site",
        "build_context",
        "generate",
        "evaluate",
        "report",
    ]
    assert any("Layer 2 未建檔" in w for w in state["warnings"])


def test_checkpoint可續跑(tmp_path):
    st = RunState.load_or_create("案", tmp_path)
    st.done("read_site", {"area_m2": 10_000.0})
    st.done("build_context")

    reloaded = RunState.load_or_create("案", tmp_path)
    assert reloaded.completed == ["read_site", "build_context"]
    assert reloaded.next_stage() == "generate"
    assert reloaded.data["read_site"]["area_m2"] == 10_000.0


def test_未知階段必須拒絕(tmp_path):
    st = RunState.load_or_create("案", tmp_path)
    with pytest.raises(ValueError):
        st.done("不存在的階段")


# ---------------------------------------------------------------- 路徑硬檢查


def test_資料層路徑實際可用():
    """本機實跑：指向 `大量圖資轉換工具` 的必要圖層都在。

    這條測試會在該專案搬遷時立刻變紅——那正是它的目的。
    """
    paths = load_data_paths()
    assert paths.layer("都市計畫分區").exists()
    assert paths.layer("既有道路").exists()


def test_缺圖層時硬停且列出所有缺項(tmp_path):
    cfg = tmp_path / "bad_paths.yaml"
    cfg.write_text(
        "sibling_repo: X:\\不存在的專案\n"
        "interpreters: {system: python}\n"
        "script_interpreter: {}\n"
        "layers:\n"
        "  甲圖層: {path: a, relative_to: sibling_repo, required: true}\n"
        "  乙圖層: {path: b, relative_to: sibling_repo, required: true}\n",
        encoding="utf-8",
    )
    with pytest.raises(DataPathError) as e:
        load_data_paths(cfg)
    msg = str(e.value)
    assert "甲圖層" in msg and "乙圖層" in msg, "必須一次列出所有缺項，不是只報第一項"


def test_直譯器分派正確():
    """實測結論（2026-08-30）：slope_check/make_maps 需 QGIS python，urbanplan_fetch 不用。"""
    paths = load_data_paths()
    assert paths.script_interpreter["slope_check.py"] == "qgis"
    assert paths.script_interpreter["make_maps.py"] == "qgis"
    assert paths.script_interpreter["urbanplan_fetch.py"] == "system"
