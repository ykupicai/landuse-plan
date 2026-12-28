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
    "細絲不侵蝕就量相鄰": ("solid = b.buffer(-_SLIVER)", "solid = b"),
    "角碰角也算相鄰": ("_TOUCH_MIN = 1.0", "_TOUCH_MIN = 0.0"),
    "相鄰一律為零": ("return length if length >= _TOUCH_MIN else 0.0", "return 0.0"),
    "細絲把兩塊連成一塊": ("_polys(unary_union([g]).buffer(-_SLIVER))", "_polys(unary_union([g]).buffer(0))"),
    "基地邊界也當路緣": ("n < _EDGE_MIN or LineString([a, b]).intersection(rim).length > 0.5 * n", "n < _EDGE_MIN"),
    "歪斜一律零": ("return abs(sum(d * n", "return 0 * abs(sum(d * n"),
    "單向道路當成垂直": ("    if not cross:\n        return None", "    if not cross:\n        return 0.0"),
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
    "街廓上限不看型態": ('dims[housing]["深度"][1] * dims[housing]["長度"][1]', 'dims["集合住宅"]["深度"][1] * dims["集合住宅"]["長度"][1]'),
    "街廓過大不警示": ("PASS if _snap(a, block_max) <= block_max else WARN", "PASS"),
    "型態打錯不報": ("if housing not in dims:", "if False:"),
    "警示不排前": ("order = {WARN: 0, UNKNOWN: 1, PASS: 2}", "order = {WARN: 2, UNKNOWN: 1, PASS: 0}"),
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
