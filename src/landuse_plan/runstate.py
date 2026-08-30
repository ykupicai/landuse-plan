# -*- coding: utf-8 -*-
"""執行狀態 checkpoint。長時間作業中斷後可續跑，不重工（全域工作準則要求）。

每完成一個主要階段就落地一次。狀態檔同時是「這次跑了什麼」的稽核紀錄——
包含判準檔來源與資料層版本，讓事後能回答「這個數字是用哪一版規範算的」。
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

STAGES = ("read_site", "build_context", "generate", "evaluate", "report")


@dataclass
class RunState:
    case: str
    out_dir: str
    completed: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    # 輸入指紋。續跑前比對；不符即捨棄舊 checkpoint。沒有這個，換了輸入卻沿用
    # 舊中間產物會拿舊結果配新標題——無聲錯誤。
    fingerprint: str = ""

    def reset(self, reason: str) -> None:
        self.completed = []
        self.data = {}
        self.warnings = [f"checkpoint 已重置：{reason}"]
        self.save()

    @property
    def path(self) -> Path:
        return Path(self.out_dir) / "run_state.json"

    def done(self, stage: str, payload: dict | None = None) -> None:
        if stage not in STAGES:
            raise ValueError(f"未知階段：{stage}（合法值：{STAGES}）")
        if stage not in self.completed:
            self.completed.append(stage)
        if payload:
            self.data[stage] = payload
        self.save()

    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)
        self.save()

    def next_stage(self) -> str | None:
        for s in STAGES:
            if s not in self.completed:
                return s
        return None

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @classmethod
    def load_or_create(cls, case: str, out_dir: Path) -> "RunState":
        p = Path(out_dir) / "run_state.json"
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            return cls(**raw)
        return cls(case=case, out_dir=str(out_dir))
