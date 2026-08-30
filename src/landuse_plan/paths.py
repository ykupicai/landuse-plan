# -*- coding: utf-8 -*-
"""資料層路徑解析與啟動硬檢查。

本產線不複製圖資，全部指向 `大量圖資轉換工具`。這個決定省下 26GB 與「兩份圖資不同步」
的維護債，代價是路徑耦合。緩解方式只有一個：**啟動時就查，缺什麼立刻硬停並說清楚缺哪一項**。

不接受靜默降級。靜默降級在這個領域的後果是「數字照樣算出來，但算錯了」，
而錯誤要到都委會才浮現。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = REPO_ROOT / "config" / "data_paths.yaml"


class DataPathError(RuntimeError):
    """資料層路徑不可用。這是硬停，不是警告。"""


@dataclass(frozen=True)
class ResolvedLayer:
    name: str
    path: Path
    required: bool
    exists: bool
    note: str = ""
    version: str = ""  # 自圖層目錄的 `.版本.txt` 讀出的第一行；空字串＝無版本檔
    sidecars_missing: tuple[str, ...] = ()  # shapefile 缺少的必要輔助檔


# shapefile 的必要輔助檔。只檢主檔會讓「缺 .prj」這種在 EPSG:3826 產線裡會出事的
# 情形通過檢查——座標系推測錯誤是無聲的。
_SHP_SIDECARS = (".dbf", ".shx", ".prj")


def _read_version(path: Path) -> str:
    """讀圖層旁的 `.版本.txt`（沿用 `大量圖資轉換工具` 的既有慣例）。"""
    folder = path if path.is_dir() else path.parent
    vf = folder / ".版本.txt"
    if not vf.exists():
        return ""
    try:
        for line in vf.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                return line.strip()
    except OSError:
        return ""
    return ""


@dataclass(frozen=True)
class DataPaths:
    sibling_repo: Path
    interpreters: dict[str, str]
    script_interpreter: dict[str, str]
    layers: dict[str, ResolvedLayer]

    def layer(self, name: str) -> Path:
        lyr = self.layers.get(name)
        if lyr is None:
            raise DataPathError(f"未登錄的圖層：{name}（請先加進 config/data_paths.yaml）")
        if not lyr.exists:
            raise DataPathError(f"圖層不可用：{name} → {lyr.path}")
        return lyr.path

    def interpreter_for(self, script: str) -> str:
        """回傳該腳本該用哪個直譯器的可執行路徑。

        ★ 未登錄者**硬錯**，不預設系統 Python。

        CLAUDE.md 的規則是「新接一支 sibling 腳本前先實跑 `--help` 並確認有無
        deferred import，再登錄」。靠註解要求人照做不可靠，讓程式強制它。
        猜錯的後果不只是 ModuleNotFoundError——`slope_check.py` 的 osgeo 是函式內
        deferred import，猜成系統 Python 會過 `--help`、跑到一半才炸。
        """
        kind = self.script_interpreter.get(script)
        if kind is None:
            raise DataPathError(
                f"腳本 `{script}` 未登錄直譯器。請先實跑確認相依（注意 deferred import），"
                "再加進 config/data_paths.yaml 的 script_interpreter。"
            )
        return self.interpreters[kind]

    def versions(self) -> dict[str, str]:
        """各圖層的版本字串，寫進 run_state 供事後追溯「這數字用哪版圖資算的」。"""
        return {n: l.version for n, l in self.layers.items() if l.version}

    def sibling_script(self, script: str) -> Path:
        return self.sibling_repo / "scripts" / script


def load_data_paths(config: Path | None = None, *, strict: bool = True) -> DataPaths:
    """載入並檢查資料層路徑。

    strict=True（預設）時，任一 required 圖層不存在即拋 DataPathError，
    訊息中列出**所有**缺項而不是第一項——一次修完比修一輪跑一輪好。
    """
    cfg_path = config or DEFAULT_CONFIG
    if not cfg_path.exists():
        raise DataPathError(f"設定檔不存在：{cfg_path}")

    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    sibling = Path(cfg["sibling_repo"])

    layers: dict[str, ResolvedLayer] = {}
    for name, spec in (cfg.get("layers") or {}).items():
        raw = str(spec["path"])
        if spec.get("relative_to") == "sibling_repo":
            path = sibling / raw
        else:
            path = Path(raw)
        exists = path.exists()
        sidecars: tuple[str, ...] = ()
        if exists and path.suffix.lower() == ".shp":
            sidecars = tuple(
                s for s in _SHP_SIDECARS if not path.with_suffix(s).exists()
            )
        layers[name] = ResolvedLayer(
            name=name,
            path=path,
            required=bool(spec.get("required", True)),
            exists=exists,
            note=str(spec.get("note", "")),
            version=_read_version(path) if exists else "",
            sidecars_missing=sidecars,
        )

    interpreters = dict(cfg.get("interpreters") or {})

    if strict:
        problems: list[str] = []

        if not sibling.exists():
            problems.append(f"  ✗ sibling_repo：{sibling}（整個相依專案不存在）")
        for l in layers.values():
            if l.required and not l.exists:
                problems.append(f"  ✗ {l.name}：{l.path}")
            elif l.exists and l.sidecars_missing:
                problems.append(
                    f"  ✗ {l.name}：{l.path} 缺輔助檔 {'、'.join(l.sidecars_missing)}"
                    "（缺 .prj 會導致座標系推測錯誤，是無聲的）"
                )

        # 直譯器路徑也要檢查。雙直譯器是 ticket 01 驗掉的關鍵風險，若 QGIS 升版
        # 導致 bat 失效，這裡不擋就會拖到 ticket 04 呼叫 slope_check 時才炸——
        # 或更糟，被日後某個「失敗就走平地分支」的 fallback 吃掉變成靜默降級。
        for kind, exe in interpreters.items():
            if kind == "system":
                continue  # 裸名稱依 PATH 解析，見 interpreter_for 的說明
            if not Path(exe).exists():
                problems.append(f"  ✗ 直譯器 {kind}：{exe}")

        if problems:
            raise DataPathError(
                "資料層／執行環境檢查未通過，硬停。下列項目有問題：\n"
                + "\n".join(problems)
                + "\n本產線不複製圖資、指向 `大量圖資轉換工具`；"
                "該專案若搬遷或 QGIS 升版，請更新 config/data_paths.yaml。"
            )

    return DataPaths(
        sibling_repo=sibling,
        interpreters=interpreters,
        script_interpreter=dict(cfg.get("script_interpreter") or {}),
        layers=layers,
    )
