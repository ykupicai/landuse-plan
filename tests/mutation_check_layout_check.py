"""配置自動檢查的突變檢查：把機制改壞，測試必須變紅。
在暫存資料夾的副本上改，不動原始檔；4 個一組平行跑。
用法：python -X utf8 tests/mutation_check_layout_check.py"""

import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES = {
    "不查重疊漏空": ("or union.symmetric_difference(site).area > _CLOSE * site.area", ""),
    "不查加總": ("abs(total - site.area) > _CLOSE * site.area or union.symmetric_difference(site).area > _CLOSE * site.area", "False"),
    "細絲不侵蝕就量相鄰": ("_near_length(a, b.buffer(-_SLIVER))", "_near_length(a, b)"),
    "角碰角也算相鄰": ("_TOUCH_MIN = 1.0", "_TOUCH_MIN = 0.0"),
    "相鄰一律為零": ("return length if length >= _TOUCH_MIN else 0.0", "return 0.0"),
    "細絲把兩塊連成一塊": ("_polys(unary_union([g]).buffer(-_SLIVER))", "_polys(unary_union([g]).buffer(0))"),
    "基地邊界也當路緣": ("n < _EDGE_MIN or LineString([a, b]).intersection(rim).length > 0.5 * n", "n < _EDGE_MIN"),
    "歪斜一律零": ("return abs(off), base", "return 0.0, base"),
    "單向道路當成垂直": ("    if not cross:\n        return None", "    if not cross:\n        return 0.0, base, base + 90"),
    "歪斜門檻放寬": ('<= r["道路偏離垂直上限_度"]', '<= 3 * r["道路偏離垂直上限_度"]'),
    "歪斜門檻收緊": ('<= r["道路偏離垂直上限_度"]', '<= 0.4 * r["道路偏離垂直上限_度"]'),
    "沒劃也通過": ('WARN, "未劃，也沒有寫理由"', 'PASS, "未劃，也沒有寫理由"'),
    "理由不採計": ("elif c.reasons.get(name):", "elif False:"),
    "不看計畫區缺額": ("[x for x in c.shortages or () if x not in", "[x for x in () if x not in"),
    "缺額沒給不說": ("if c.shortages is None:", "if False:"),
    "停車缺資料當通過": ('Check("停車需求", UNKNOWN', 'Check("停車需求", PASS'),
    "停車只要有人口就算": ("c.population is None or c.cars_per_person is None", "c.population is None"),
    "外停比例沒乘": ('* r["停車_外停比例"] ', ""),
    "停車比較反向": ("PASS if _snap(have, need) >= need", "PASS if _snap(have, need) <= need"),
    "公園只看最大一處": ('enumerate(f.pieces.get(name, ()), 1)', 'enumerate(f.pieces.get(name, ())[:1], 1)'),
    "公園門檻不吸附浮點": ("_snap(a, low) >= low", "a >= low"),
    "公園最小面積不查": ("PASS if _snap(a, low) >= low else WARN", "PASS"),
    "綠地不計入": ('for k in r["公園類用地"])', 'for k in ("公園",))'),
    "占比不查": ("PASS if _snap(green, low * f.site_area) >= low * f.site_area else WARN", "PASS"),
    "總量不查": ("PASS if ok else WARN, f\"變更前", "PASS, f\"變更前"),
    "總量沒給當通過": ('Check("公園類總量", UNKNOWN', 'Check("公園類總量", PASS'),
    "鄰嫌惡設施不警示": ("PASS if m == 0 else WARN", "PASS"),
    "街廓上限不看型態": ('block_max = d["深度"][1] * d["長度"][1]', 'block_max = 12600'),
    "街廓過大不警示": ("PASS if _snap(a, block_max) <= block_max else WARN", "PASS"),
    "型態打錯不報": ("if housing not in dims:", "if False:"),
    "歪斜一律只提示": ("elif f.skew_matched:", "elif True:"),
    "周邊斜街不採計": ("elif f.skew_matched:", "elif False:"),
    "只比一個方向": ("_streets_follow(worst[1:], outer, site)", "_streets_follow(worst[1:2], outer, site)"),
    "遠處街道也算": ("_STREET_R = 100.0", "_STREET_R = 2000.0"),
    "裁切線當成街道": ("for e in _edges(p, zone)]", "for e in _edges(p, site)]"),
    "短路緣也算街道": ("_STREET_MIN = 30.0", "_STREET_MIN = 0.0"),
    "公兒不算公園": ('(name, *r["視同"].get(name, ()))', "(name,)"),
    "沒給道路當通過": ('Check(k, UNKNOWN, "未提供既有道路', 'Check(k, PASS, "未提供既有道路'),
    "斷頭不報": ("    elif dead:", "    elif False:"),
    "路端一律當接上": ("math.inf if existing.is_empty else end.distance(existing)", "0.0"),
    "既有道路為空當接上": ("math.inf if existing.is_empty else", "0.0 if existing.is_empty else"),
    "路端不看往內深度": ("if deep.difference(p.buffer(0.05)).length < 0.05:", "if True:"),
    "路端長度不設限": ("_END_MAX = 40.0", "_END_MAX = 5.0"),
    "路端往內方向取垂直": ("ix, iy = fore[0] - back[0], fore[1] - back[1]", "ix, iy = -(chain.coords[-1][1] - chain.coords[0][1]), chain.coords[-1][0] - chain.coords[0][0]"),
    "迴車道重複計": ("return [max((c for c in out if c.intersects(g)), key=lambda c: c.length) for g in _groups(out)]", "return out"),
    "內環的路端漏看": ("for ring in (p.exterior, *p.interiors):\n        xy = [q[:2] for q in ring.coords][:-1]", "for ring in (p.exterior,):\n        xy = [q[:2] for q in ring.coords][:-1]"),
    "臨路細絲不侵蝕": ("unary_union([g.buffer(-_SLIVER) for g in (inner, outer)])", "unary_union([inner, outer])"),
    "臨路不計區外道路": ("for g in (inner, outer)])", "for g in (inner,)])"),
    "臨路不計區內道路": ("for g in (inner, outer)])", "for g in (outer,)])"),
    "臨路比不查": ("PASS if _snap(q, low) >= low else WARN", "PASS"),
    "住宅離路不查": ("PASS if _snap(f.far_home, top) <= top else WARN", "PASS"),
    "離路距離不看型態": ('_dims(rules, housing)["深度"][1] / 2', "25.0"),
    "沒給建物當通過": ('UNKNOWN, "未提供現有建物', 'PASS, "未提供現有建物'),
    "住宅壓建物也算公設": ('if k not in r["非公設用地"]', ""),
    "保留與否自行假設": ("if c.keep_buildings is None:", "if False:"),
    "要保留也放行": ("WARN if c.keep_buildings else PASS", "PASS"),
    "警示不排前": ("{WARN: 0, UNKNOWN: 1, NOTE: 2, PASS: 3}", "{WARN: 3, UNKNOWN: 2, NOTE: 1, PASS: 0}"),
}


def run(item):
    name, (a, b) = item
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        shutil.copytree(ROOT / "src", t / "src", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "config", t / "config")
        (t / "tests").mkdir()
        shutil.copy(ROOT / "tests" / "test_layout_check.py", t / "tests")
        src = t / "src" / "landuse_plan" / "layout_check.py"
        text = src.read_text(encoding="utf-8")
        if text.count(a) != 1:
            return name, f"定位失效（{text.count(a)}）"
        src.write_text(text.replace(a, b), encoding="utf-8")
        (t / "tests" / "conftest.py").write_text(
            "import landuse_plan, pathlib\nassert pathlib.Path(landuse_plan.__file__).resolve().is_relative_to(pathlib.Path(__file__).resolve().parents[1])\n",
            encoding="utf-8",
        )
        env = {**os.environ, "PYTHONPATH": str(t / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
        cmd = [sys.executable, "-X", "utf8", "-m", "pytest", "-qx", "-p", "no:cacheprovider", "--rootdir", tmp, "tests"]
        r = subprocess.run(cmd, cwd=tmp, env=env, capture_output=True)
        return name, {0: "GREEN", 1: "RED"}.get(r.returncode, f"異常 rc={r.returncode}")


def main() -> int:
    items = [("（未改動，應為 GREEN）", ("_SLIVER = 0.1", "_SLIVER = 0.1")), *CASES.items()]
    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(run, items))
    for name, s in res:
        print(s, name)
    bad = [n for n, s in res[1:] if s != "RED"] + ([res[0][0]] if res[0][1] != "GREEN" else [])
    print("未抓到：", bad or "無", f"（共 {len(CASES)} 點）")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
