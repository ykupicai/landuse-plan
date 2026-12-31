"""骨架產生器突變檢查：把機制改壞，測試必須變紅。用法：python -X utf8 tests/mutation_check_skeleton.py"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "landuse_plan" / "skeleton.py"

CASES = {
    "（未改動，應為 GREEN）": ("_PROBE_STEP = 2.0", "_PROBE_STEP = 2.0"),  # 這條紅，其餘的 RED 都不算數
    "不限街道寬度上限": ("_STREET_W = (3.5, 32.0)", "_STREET_W = (3.5, 9999.0)"),
    "掃描距離縮到邊界道路內": ("_PROBE_MAX = 70.0", "_PROBE_MAX = 20.0"),
    "格網角度不轉正": ("ang, o = grid_angle(site), site.centroid", "ang, o = 0.0, site.centroid"),
    "對側街口不合併": ("_ALIGN = 5.0", "_ALIGN = 0.0"),
    "合併容差過寬": ("_ALIGN = 5.0", "_ALIGN = 25.0"),
    "斷頭不收邊": ("if served.distance(pt) <= _SERVED:", "if True:"),
    "不報錯位": ("sk.warnings + _offset_warnings(sk, mouths)", "sk.warnings"),
    "忽略住宅型態深度": ('tuple(dims[housing]["深度"])', 'tuple(dims["集合住宅"]["深度"])'),
    "尖角不剔出": ("or p.area / r.area < 0.7", ""),
    "不找凹角": ("for p in _reflex_vertices(site):", "for p in []:"),
    "凹角判成凸角": ("if turn < -45", "if turn > 45"),
    "街口不加分": ("sum(1 - m.skew / 45 for m in k.mouths)", "0"),
    "畸零地遺失": ("(left if _short(p)", "(list() if _short(p)"),
    "主導方向改取平均": ("if abs(near(t, best)) <= 3]", "]"),
    "方案不要求差異": ("> 0.3 * max(", ">= 0 * max("),
    "不沿界開路": ("for c in combinations(sides, r)]", "for c in combinations([], r)]"),
    "彎折邊也開路": ("and chord >= 0.97 * run.length", ""),
    "沿界開路免代價": ("_PERIM_COST = 1.0", "_PERIM_COST = -3.0"),
    "一律收掉尾段": ("<= rng[1] * 1.3:", "<= 9999:"),
    "一律通到底": ("<= rng[1] * 1.3:", "<= -1:"),
    "不查連通": ("if any(p.distance(roads_out) > _SERVED for p in _polys(roads)):", "if False:"),
    "只用正交": ("return [(u, v) for u in axes[0] for v in axes[1]]", "return [(0.0, 0.0)]"),
    "單一斜街也另立方位": ("if len(g) == top and backed(", "if backed("),
    "轉角正負號相反": ("return (a + 90) % 180 - 90", "return -((a + 90) % 180 - 90)"),
    "斜向路寬不補正": ("w = width / det", "w = width * det * det"),
    "大塊剩餘地不加重": ("15 * max(0.0, waste - 0.15)", "0"),
    "道路過量不扣": ("+ 30 * over", ""),
    "過深街廓不扣": ("+ 5 * deep", ""),
    "不比鄰區尺度": ("+ 2 * fit", ""),
    "鄰區尺度沒接上": ("near_area * s.area / site.area if near_area else None", "None"),
    "範圍切到的街廓也算": ("and not p.intersects(edge)", ""),
    "小路也當大路": ("and not near.buffer(-(_MAIN_W / 2 - 0.3)).is_empty", ""),
    "轉角也比間距": ("and d > 0.98 * along", ""),
    "路口過密沒接上": (" + _dense_junctions(sk.roads, s, rd, mouths)", ""),
    "路口不外擴": ("sk_roads.buffer(0.05)", "sk_roads"),
    "延伸越過凹口": ("if p.intersection(core).length > 0.5]", "]"),
    "延伸不設終點": ("ends[e] = reach[e]  # 伸到界外再裁", "ends[e] += -far if e == 0 else far  # 伸到界外再裁"),
    "斜邊界不延伸": ("ends[e] = reach[e]  # 伸到界外再裁", "pass  # 伸到界外再裁"),
    "單一斜街帶動格網": (" and backed(sum(g) / len(g))", ""),
    "不看另一向的街道": ("for t in turns) >= 2", "for t in turns) >= 4"),
    "少接街口不扣": ("_MISS_COST = 4.0", "_MISS_COST = 0.0"),
    "漏接一個就扣": ("max(0.0, 1 - 2 * connected / total)", "(1 - connected / total)"),
    "少接街口沒接上": (" + _miss_penalty(sk.connected, len(mouths0))", ""),
    "既有街口也罰": ("and not old and", "and"),
}


def main() -> int:
    orig = SRC.read_bytes()
    text = orig.decode("utf-8")
    alive = []
    try:
        for name, (a, b) in CASES.items():
            if text.count(a) != 1:
                alive.append(name)
                print("定位失效", name, text.count(a))
                continue
            SRC.write_bytes(text.replace(a, b).encode("utf-8"))
            r = subprocess.run([sys.executable, "-X", "utf8", "-m", "pytest", "-qx", "-p", "no:cacheprovider", "tests/test_skeleton.py"], cwd=ROOT, capture_output=True)
            print("RED  " if r.returncode == 1 else "GREEN", name, "" if r.returncode in (0, 1) else f"(rc={r.returncode})")
            if r.returncode != (0 if a == b else 1):
                alive.append(name)
    finally:
        SRC.write_bytes(orig)
    print("未抓到：", alive or "無")
    return bool(alive)


if __name__ == "__main__":
    sys.exit(main())
