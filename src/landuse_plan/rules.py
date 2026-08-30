# -*- coding: utf-8 -*-
"""判準載入：Layer 1（全國規範）＋ Layer 2（個別都市計畫加碼），兩層取嚴。

★ ticket 01 只實作 Layer 1 的載入與單一 ratio 類型。Layer 2 的取嚴合併、缺檔警示
  由 **ticket 03** 補；02 補齊 Layer 1 全部可計算條文與 width/geometry/intensity 類型。
  這裡先把 RuleSet 的形狀立好，讓 02/03 只加資料與分支、不動介面。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RULES_DIR = REPO_ROOT / "config" / "rules"


@dataclass(frozen=True)
class Rule:
    id: str
    名稱: str
    條號: str
    類型: str  # ratio / width / geometry / intensity / note
    級別: str
    provenance: str
    spec: dict[str, Any]  # 各類型自己的欄位（分子／分母／門檻／比較…）
    備註: str = ""
    查證: str = ""
    層級: str = "layer1"

    def threshold_for(self, target_zone: str) -> float | None:
        """門檻可能依變更後分區而異（例：三十四點住宅區 40%、工業區 30%）。"""
        th = self.spec.get("門檻")
        if th is None:
            return None
        if isinstance(th, dict):
            if target_zone in th:
                return float(th[target_zone])
            return float(th["預設"]) if "預設" in th else None
        return float(th)


@dataclass(frozen=True)
class RuleSet:
    法源: str
    法源版本: str
    法源查核日期: str
    rules: tuple[Rule, ...]
    layer2_plan_area: str | None = None
    layer2_missing: bool = False
    sources: tuple[str, ...] = field(default_factory=tuple)

    def by_id(self, rule_id: str) -> Rule | None:
        for r in self.rules:
            if r.id == rule_id:
                return r
        return None


def _parse_rules(doc: dict, 層級: str) -> list[Rule]:
    out: list[Rule] = []
    for item in doc.get("檢核項目") or []:
        known = {"id", "名稱", "條號", "類型", "級別", "provenance", "備註", "查證"}
        out.append(
            Rule(
                id=item["id"],
                名稱=item.get("名稱", item["id"]),
                條號=item.get("條號", ""),
                類型=item.get("類型", "note"),
                級別=item.get("級別", "參考"),
                provenance=item.get("provenance", "未標註"),
                spec={k: v for k, v in item.items() if k not in known},
                備註=item.get("備註", ""),
                查證=item.get("查證", ""),
                層級=層級,
            )
        )
    return out


def load_ruleset(
    layer1_path: Path | None = None,
    layer2_path: Path | None = None,
    *,
    plan_area: str | None = None,
) -> RuleSet:
    """載入判準。

    layer2_path 為 None 時，`layer2_missing` 為真——下游**必須**顯示
    「Layer 2 未建檔，Gate 結果僅供參考」。這不是可選的提醒：只查全國規範會對
    有加碼規定的計畫區給出「遠超門檻、過關」的錯誤結論，而錯誤是無聲的。
    """
    l1 = layer1_path or (DEFAULT_RULES_DIR / "layer1_農業區變更審議規範.yaml")
    if not l1.exists():
        raise FileNotFoundError(f"Layer 1 判準檔不存在：{l1}")

    doc1 = yaml.safe_load(l1.read_text(encoding="utf-8"))
    rules = _parse_rules(doc1, "layer1")
    sources = [str(l1)]

    # ticket 03 會在此加入 Layer 2 載入與「同 id 取嚴」合併。
    layer2_missing = layer2_path is None

    return RuleSet(
        法源=doc1.get("法源", ""),
        法源版本=doc1.get("法源版本", ""),
        法源查核日期=str(doc1.get("法源查核日期", "")),
        rules=tuple(rules),
        layer2_plan_area=plan_area,
        layer2_missing=layer2_missing,
        sources=tuple(sources),
    )
