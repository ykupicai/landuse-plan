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

        未登錄者一律回系統 Python——但呼叫端應先確認，因為猜錯的後果是
        ModuleNotFoundError（會報錯，可接受）或更糟的部分功能失效。
        """
        kind = self.script_interpreter.get(script, "system")
        return self.interpreters[kind]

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
        layers[name] = ResolvedLayer(
            name=name,
            path=path,
            required=bool(spec.get("required", True)),
            exists=path.exists(),
            note=str(spec.get("note", "")),
        )

    if strict:
        missing = [l for l in layers.values() if l.required and not l.exists]
        if not sibling.exists():
            missing.insert(
                0,
                ResolvedLayer("sibling_repo", sibling, True, False, "整個相依專案不存在"),
            )
        if missing:
            lines = "\n".join(f"  ✗ {l.name}：{l.path}" for l in missing)
            raise DataPathError(
                "資料層路徑檢查未通過，硬停。缺少下列項目：\n"
                f"{lines}\n"
                "本產線不複製圖資、指向 `大量圖資轉換工具`；該專案若搬遷，"
                "請更新 config/data_paths.yaml。"
            )

    return DataPaths(
        sibling_repo=sibling,
        interpreters=dict(cfg.get("interpreters") or {}),
        script_interpreter=dict(cfg.get("script_interpreter") or {}),
        layers=layers,
    )
