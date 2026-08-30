# 05 — 清冊與 DXF 輸入 adapter

**What to build:** 使用者除了 SHP/GPKG 之外，還能用地號清冊 xlsx 或 CAD 圖面（DXF）起案，下游行為完全一致。並確保產線讀得動真實的、髒的 CAD 圖面。

**Blocked by:** 04 — 真實基地輸入與對位

**Model:** Sonnet — 檔案格式處理，邊界清楚，失敗會直接拋例外。

**Status:** ready-for-agent

- [ ] 地號清冊 xlsx 起案：接既有 `tcdgis-parcels-to-shp` 產線取官方地籍
- [ ] DXF 起案：可指定要讀哪個圖層作為計畫範圍
- [ ] 三種輸入（清冊／SHP·GPKG／DXF）收斂為同一份 EPSG:3826 polygon 內部表示，**下游完全無差別**
- [ ] 讀檔健壯性 smoke test：以善化案細計大圖（`土地使用方案(細計)` DWG，經 progeCAD 轉 DXF）為髒資料測資
- [ ] smoke test 只斷言：圖層讀得出、多邊形閉合、算得出面積
- [ ] smoke test **明確不斷言任何規劃或判準的正確性，不以其數字校準任何參數**（該案為特例，使用者已明確排除其作為回測基準）
- [ ] 遇到未閉合多段線、重複疊線、註記混在幾何圖層等情形時，明確報出問題所在，不得靜默略過
