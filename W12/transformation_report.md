## 轉換摘要 － 對應評分：reproducibility

- 處理前總列數：219　處理後總列數：8
- 被排除／隔離的列數：211
  - 原因統計：`invalid_MARITAL_STATUS` 73 列、`invalid_AGE_format` 27 列、`invalid_signup_at` 24 列、`out_of_range_AGE` 19 列、`exact_duplicate` 17 列、`duplicate_ID` 17 列、`invalid_BILL_AMT1_format` 13 列、`missing_ID` 12 列、`invalid_PAY_0_format` 9 列。
- 做了哪些轉換（逐步寫，至少三個步驟或三個欄位各自的處理）：
  1. `MARITAL_STATUS`：去除前後空白並統一轉成小寫；只接受 `single`、`married`、`divorced`，其他類別的資料列隔離。
  2. `AGE`、`PAY_0`、`default`、`LEAK_FUTURE_DEFAULT`：轉換為數值整數型別並檢查範圍；`AGE` 限制 18–100、`PAY_0` 限制 -2–9，`default` 與 `LEAK_FUTURE_DEFAULT` 限制為 0/1，不符合格式或範圍的資料列隔離。
  3. `BILL_AMT1`：轉換為數值型別，無法轉換的非空資料列隔離；未自行設定數值上下限。
  4. `signup_at`：解析為日期時間並統一轉成 UTC，無法解析的非空資料列隔離。
  5. `ID`：檢查缺值與唯一性；空白 ID、重複 ID 及完全重複資料列隔離。
- missing_rate：依欄位統計如下：`ID` 5.48%、`AGE` 23.74%、`MARITAL_STATUS` 0%、`PAY_0` 0%、`BILL_AMT1` 36.07%、`default` 0%、`signup_at` 0%、`LEAK_FUTURE_DEFAULT` 0%。
  - 計算方式與範圍：各欄位的缺值筆數 ÷ 原始資料總列數 219；空白字串與 NA 都視為缺值。這些數字是清洗程式執行時、清洗前計算的欄位缺漏率。
  - 注意：若評分門檻為每個欄位 missing_rate < 20%，目前 `AGE`（23.74%）及 `BILL_AMT1`（36.07%）未達門檻；其他欄位符合。
- random seed：42（固定值，確保重跑結果一致）
