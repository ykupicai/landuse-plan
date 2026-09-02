# -*- coding: utf-8 -*-
"""判準載入：Layer 1（全國規範）＋ Layer 2（個別都市計畫加碼），兩層取嚴。

★ ticket 01 立好 RuleSet 的形狀；**ticket 02** 補齊 Layer 1 全部可計算條文
  （ratio / width / geometry / intensity 四型共 11 條）與待人工確認清單；
  **ticket 06R3 A 部**接上 Layer 2 的取嚴合併（原 ticket 03）。

## 合併規則（CLAUDE.md 三）

| Layer 2 項目 | 有 `對應layer1` | 處置 |
|---|---|---|
| 同一量測對象、門檻較嚴 | 有 | **取嚴**，覆寫該 Layer 1 條的門檻，並留痕 |
| 同一量測對象、門檻較鬆 | 有 | 保留 Layer 1（取嚴是雙向的），並留痕 |
| **不同量測對象** | **無** | **獨立新增一條**，不與任何 Layer 1 條合併 |

★★ 第三列是本檔最容易做錯的地方。善化 Layer 2 的「連接部分 ≥100 公尺」量的是
   **臨路長度**，而 Layer 1 十三點的「連接部分 ≥30 公尺」量的是**基地頸部寬度**
   ——條文用語相同、量測對象不同。把它掛到十三點上會拿臨路長度去卡形狀。
   本產線先前正是在十三點上犯過這個錯（拿道路接觸長度 156 m 去填形狀條文）。
   判別法只有一個：**YAML 有沒有寫 `對應layer1`**。沒寫就是獨立項，
   載入端**不得**依 id 相同或名稱相似自行配對。

## 取嚴要留痕

覆寫後的 `Rule.門檻來源` 記「Layer 2 加碼（<計畫區>）：全國 X → 本計畫區 Y」，
一路帶到 `GateItem.門檻來源` 與比較表。只印 15% 而不說原本是 10%，
審查者無從判斷是誰要求的，也無從察覺 Layer 2 有沒有真的生效。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .seams import ManualItem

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
    # 門檻是哪一層給的；空字串 ＝ 單一來源。取嚴合併後由 `_merge_layer2` 填。
    門檻來源: str = ""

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

    def applies_to(self, target_zone: str) -> bool:
        """本條是否規範此種案件。

        ★ 與「門檻未定義」不同：`適用分區` 未列的分區代表**條文本身不規範**
          （三十點只規範變更為住宅社區），應回「不適用」；而 `門檻` 查無值代表
          條文有規範但本產線尚未登錄門檻，應回「無法判定」。兩者混用會讓
          工業區案永遠停在「未完成判定」，或讓未登錄門檻的案子被當成不必檢核。
        """
        zones = self.spec.get("適用分區")
        if not zones:
            return True
        return target_zone in zones


@dataclass(frozen=True)
class RuleSet:
    法源: str
    法源版本: str
    法源查核日期: str
    rules: tuple[Rule, ...]
    layer2_plan_area: str | None = None
    layer2_missing: bool = False
    # 本次實際套用的 Layer 2 檔（供輸出端與稽核回查）。缺檔時為空。
    layer2_source: str = ""
    layer2_法源: str = ""
    layer2_法源出處: str = ""
    # 取嚴留痕：`{rule_id: 說明}`。
    layer2_overrides: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    sources: tuple[str, ...] = field(default_factory=tuple)
    # 不可計算條文。**刻意與 rules 分開**——進了 rules 就會出現在 Gate 逐項表，
    # 等於宣稱檢核過了。理由見 seams.ManualItem。
    manual_items: tuple[ManualItem, ...] = field(default_factory=tuple)

    def by_id(self, rule_id: str) -> Rule | None:
        for r in self.rules:
            if r.id == rule_id:
                return r
        return None

    def by_manual_id(self, item_id: str) -> ManualItem | None:
        for m in self.manual_items:
            if m.id == item_id:
                return m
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


def _parse_manual_items(doc: dict) -> list[ManualItem]:
    out: list[ManualItem] = []
    for item in doc.get("待人工確認項目") or []:
        out.append(
            ManualItem(
                id=item["id"],
                名稱=item.get("名稱", item["id"]),
                條號=item.get("條號", ""),
                理由=item.get("理由", ""),
                provenance=item.get("provenance", "未標註"),
                級別=item.get("級別", "應辦"),
                查證=item.get("查證", ""),
            )
        )
    return out


_STRICTER = {"gte": max, "lte": min}


def find_layer2(plan_area: str | None, rules_dir: Path | None = None) -> Path | None:
    """依計畫區名找 Layer 2 判準檔。

    ★ 以檔內的 `計畫區` 欄為準，**不是檔名**。檔名只是慣例，改名或多語系命名都可能
      讓比對失效，而失效的後果是靜默走回「只查全國規範」——那正是本層要擋的錯誤。
    ★ 同一計畫區有多個檔時**硬錯**：不猜哪一份才算數。
    """
    if not plan_area:
        return None
    d = rules_dir or DEFAULT_RULES_DIR
    hits: list[Path] = []
    for f in sorted(d.glob("layer2_*.yaml")):
        try:
            doc = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        except Exception:  # noqa: BLE001 — 壞檔不得擋住整條產線，但要被看見
            continue
        if str(doc.get("計畫區", "")).strip() == plan_area.strip():
            hits.append(f)
    if len(hits) > 1:
        raise ValueError(
            f"計畫區「{plan_area}」有多份 Layer 2 判準檔：{[str(h) for h in hits]}。"
            "不得自行挑一份——加碼規定不同會直接改變法定判定。請合併或移除多餘者。"
        )
    return hits[0] if hits else None


def _merge_layer2(
    rules: list[Rule], doc2: dict, plan_area: str
) -> tuple[list[Rule], list[tuple[str, str]]]:
    """把 Layer 2 併進 Layer 1：同對象取嚴、無對應者獨立新增。"""
    out = list(rules)
    overrides: list[tuple[str, str]] = []
    by_id = {r.id: i for i, r in enumerate(out)}
    for r2 in _parse_rules(doc2, "layer2"):
        target = r2.spec.get("對應layer1")
        if not target:
            # ★ 獨立項。**不得**依 id 相同或名稱相似自行配對——
            #   量測對象不同的兩條合併，就是把一個條文的量值拿去卡另一個條文。
            out.append(
                Rule(
                    id=r2.id, 名稱=r2.名稱, 條號=r2.條號, 類型=r2.類型, 級別=r2.級別,
                    provenance=r2.provenance, spec=r2.spec, 備註=r2.備註, 查證=r2.查證,
                    層級="layer2",
                    門檻來源=f"Layer 2 獨立項（{plan_area}）：全國規範無對應條文",
                )
            )
            overrides.append(
                (r2.id, f"Layer 2 獨立新增（{plan_area}）：全國規範無對應條文，不與任何 Layer 1 條合併")
            )
            continue
        if target not in by_id:
            raise ValueError(
                f"Layer 2 項目 `{r2.id}` 宣告 `對應layer1: {target}`，"
                f"但 Layer 1 沒有這一條。id 打錯會讓加碼門檻**靜默消失**，故硬錯。"
            )
        i = by_id[target]
        base = out[i]
        cmp_op = str(r2.spec.get("比較", base.spec.get("比較", "gte")))
        pick = _STRICTER.get(cmp_op)
        if pick is None:
            raise ValueError(f"Layer 2 項目 `{r2.id}` 的比較運算子 `{cmp_op}` 無法判斷何者較嚴")
        th1, th2 = base.spec.get("門檻"), r2.spec.get("門檻")
        if isinstance(th1, dict) or isinstance(th2, dict):
            raise ValueError(
                f"Layer 2 項目 `{r2.id}` 或其對應的 Layer 1 條門檻依分區而異（dict），"
                "本產線尚未實作分區別的取嚴合併——硬錯優於猜一個分區的值。"
            )
        strict = pick(float(th1), float(th2))
        來源 = (
            f"Layer 2 加碼（{plan_area}　{r2.條號}）：全國 {float(th1):g} → 本計畫區 "
            f"{float(th2):g}，取嚴後 {strict:g}"
            if strict != float(th1)
            else (
                f"Layer 1（全國 {float(th1):g}）：本計畫區（{r2.條號}）另有 "
                f"{float(th2):g}，取嚴後仍為全國值"
            )
        )
        spec = dict(base.spec)
        spec["門檻"] = strict
        # ★ `條號` 維持 **Layer 1 的條號**，不串成「十四／四通2(3)」。
        #   條號是該條文的識別（下游與測試都以它定位「十四點」），
        #   把兩層串在一起會讓「十四點」這個 key 消失——實測踩過：
        #   04b 的端到端測試以 `("十四", "聯外道路寬度")` 取值，串接後直接 KeyError。
        #   Layer 2 的條號改記在 `門檻來源` 與 `查證`，追溯性不減。
        out[i] = Rule(
            id=base.id, 名稱=base.名稱, 條號=base.條號,
            類型=base.類型, 級別=base.級別, provenance=base.provenance, spec=spec,
            備註=(base.備註 + "　★ " + 來源 + "。" + r2.備註).strip(),
            查證=(base.查證 + "／" + r2.查證).strip("／"),
            層級="layer1+layer2", 門檻來源=來源,
        )
        overrides.append((base.id, 來源))
    return out, overrides


def load_ruleset(
    layer1_path: Path | None = None,
    layer2_path: Path | None = None,
    *,
    plan_area: str | None = None,
    rules_dir: Path | None = None,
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
    manual_items = _parse_manual_items(doc1)
    sources = [str(l1)]

    # ★ 空清單硬錯（code-review S-2）。`doc.get("檢核項目") or []` 對打錯字的頂層鍵
    #   不會報錯，只會回空清單，於是**每一個方案都印「通過」**——一條都沒檢核，
    #   不叫通過。GateResult.status 已在下游擋一次；這裡是上游那一道，讓錯誤在載入
    #   當下就爆，而且訊息直接指向鍵名，不必去猜為什麼全部方案都合格。
    if not rules:
        raise ValueError(
            f"判準檔沒有任何檢核項目：{l1}。"
            "請確認頂層鍵名為 `檢核項目`（不是 檢核清單／檢查項目／rules）。"
            "空的判準集會讓每一個方案都被判成『通過』，因此這裡硬停。"
        )

    # ── Layer 2（ticket 06R3 A 部）
    l2 = layer2_path or find_layer2(plan_area, rules_dir)
    overrides: list[tuple[str, str]] = []
    l2_法源 = l2_出處 = ""
    if l2 is not None and Path(l2).exists():
        doc2 = yaml.safe_load(Path(l2).read_text(encoding="utf-8")) or {}
        area = str(doc2.get("計畫區", plan_area or "")).strip()
        rules, overrides = _merge_layer2(rules, doc2, area)
        manual_items = manual_items + _parse_manual_items(doc2)
        sources.append(str(l2))
        l2_法源 = str(doc2.get("法源", ""))
        l2_出處 = str(doc2.get("法源出處", ""))
        layer2_missing = False
    else:
        # ★ 語意不變（ticket 03 的既有紀律）：找不到該計畫區的 Layer 2 檔就是缺檔，
        #   下游**必須**顯示「Layer 2 未建檔，Gate 結果僅供參考」。
        #   本票讓善化有檔了，但這條路徑是給**其他**計畫區用的，不得拆掉。
        layer2_missing = True

    return RuleSet(
        法源=doc1.get("法源", ""),
        法源版本=doc1.get("法源版本", ""),
        法源查核日期=str(doc1.get("法源查核日期", "")),
        rules=tuple(rules),
        layer2_plan_area=plan_area,
        layer2_missing=layer2_missing,
        layer2_source=str(l2) if (l2 is not None and not layer2_missing) else "",
        layer2_法源=l2_法源,
        layer2_法源出處=l2_出處,
        layer2_overrides=tuple(overrides),
        sources=tuple(sources),
        manual_items=tuple(manual_items),
    )
