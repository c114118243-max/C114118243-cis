import random
import numpy as np

RANDOM_SEED = 42
random.seed(RANDOM_SEED)
np.random.seed(RANDOM_SEED)
from pathlib import Path
import hashlib
import json
import re
import pandas as pd

RANDOM_SEED = 42
BASE = Path(__file__).resolve().parent
SOURCE = BASE / "credit-dirty.csv"
OUTPUT = BASE / "credit_output"
REQUIRED = [
    "ID", "AGE", "MARITAL_STATUS", "PAY_0", "BILL_AMT1",
    "default", "signup_at", "LEAK_FUTURE_DEFAULT"
]

def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def clean_integer(series, allowed_min=None, allowed_max=None, allowed_values=None):
    raw = series.astype("string").str.strip()
    numeric = pd.to_numeric(raw.replace("", pd.NA), errors="coerce")
    is_integer = numeric.isna() | (numeric % 1 == 0)
    valid = numeric.notna() & is_integer
    if allowed_values is not None:
        valid &= numeric.isin(allowed_values)
    if allowed_min is not None:
        valid &= numeric >= allowed_min
    if allowed_max is not None:
        valid &= numeric <= allowed_max
    invalid = raw.ne("") & ~valid
    result = numeric.where(valid, pd.NA).astype("Int64")
    return result, invalid, raw

def clean_signup_at(series):
    raw = series.astype("string").str.strip()
    result = []
    invalid = []
    # Accept only explicit ISO-8601 UTC ("...Z") or an explicit numeric offset.
    utc_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
    offset_pattern = re.compile(r"^\d{4}/\d{2}/\d{2} \d{2}:\d{2}[+-]\d{2}:\d{2}$")
    for value in raw:
        if value == "":
            result.append(pd.NaT)
            invalid.append(False)
            continue
        try:
            if utc_pattern.fullmatch(value):
                dt = pd.to_datetime(value, utc=True, format="ISO8601", errors="raise")
            elif offset_pattern.fullmatch(value):
                dt = pd.to_datetime(value, format="%Y/%m/%d %H:%M%z", utc=True, errors="raise")
            else:
                raise ValueError("not an explicitly supported ISO-8601 timestamp")
            result.append(dt)
            invalid.append(False)
        except Exception:
            result.append(pd.NaT)
            invalid.append(True)
    out = pd.Series(result, index=series.index, dtype="datetime64[ns, UTC]")
    return out, pd.Series(invalid, index=series.index), raw

def main():
    if not SOURCE.exists():
        raise FileNotFoundError(
            f"找不到 {SOURCE.name}。請將 credit-dirty.csv 與本程式放在同一資料夾。"
        )
    OUTPUT.mkdir(exist_ok=True)

    # 以字串讀取，避免 pandas 自動把 ID、特殊缺值字樣或格式轉型。
    raw = pd.read_csv(SOURCE, dtype="string", keep_default_na=False)
    missing_columns = sorted(set(REQUIRED) - set(raw.columns))
    if missing_columns:
        raise ValueError(f"缺少規格必要欄位：{missing_columns}")

    original_columns = list(raw.columns)
    before_rows = len(raw)
    frame = raw.copy()
    for col in frame.columns:
        frame[col] = frame[col].astype("string").str.strip()
    frame.insert(0, "source_row", range(2, before_rows + 2))
    # AGE：非空值必須是 18–100 的整數
age_raw = frame["AGE"].astype("string").str.strip()
age_num = pd.to_numeric(age_raw, errors="coerce")
age_bad = (
    age_raw.ne("")
    & (
        age_num.isna()
        | (age_num % 1 != 0)
        | ~age_num.between(18, 100)
    )
)

# PAY_0：非空值必須是 -2–9 的整數
pay_raw = frame["PAY_0"].astype("string").str.strip()
pay_num = pd.to_numeric(pay_raw, errors="coerce")
pay_bad = (
    pay_raw.ne("")
    & (
        pay_num.isna()
        | (pay_num % 1 != 0)
        | ~pay_num.between(-2, 9)
    )
)

# signup_at：只接受 ISO-8601 UTC，且必須以 Z 結尾
signup_raw = frame["signup_at"].astype("string").str.strip()
signup_format_ok = signup_raw.str.fullmatch(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z"
).fillna(False)

signup_parse_ok = pd.Series(False, index=frame.index)
signup_parse_ok.loc[signup_format_ok] = (
    pd.to_datetime(
        signup_raw.loc[signup_format_ok],
        format="ISO8601",
        utc=True,
        errors="coerce"
    ).notna()
)

signup_bad = signup_raw.ne("") & ~signup_parse_ok

# ID：空白或重複都必須隔離
blank_id = frame["ID"].eq("")
duplicate_id = frame["ID"].ne("") & frame["ID"].duplicated(keep=False)

    # 列級隔離：空白 ID、完全重複列、同 ID 但內容不同的衝突列、
    # default 非空但不是 0/1。所有原因均明確記錄。
    exact_duplicate = frame[original_columns].duplicated(keep="first")

# 任何重複 ID 都隔離，不只處理內容不同的 ID
duplicate_id = frame["ID"].ne("") & frame["ID"].duplicated(keep=False)

eligible = ~(exact_duplicate | blank_id | duplicate_id)
conflicting_id = pd.Series(False, index=frame.index)
    eligible = ~(exact_duplicate | blank_id)
    repeated_ids = frame.loc[eligible & frame["ID"].duplicated(keep=False), "ID"]
    conflicting_ids = set()
    for key in repeated_ids.unique():
        group = frame.loc[eligible & frame["ID"].eq(key), original_columns]
        if len(group.drop_duplicates()) > 1:
            conflicting_ids.add(key)
    conflicting_id = eligible & frame["ID"].isin(conflicting_ids)

    default_text = frame["default"].astype("string").str.strip()
    invalid_default = default_text.ne("") & ~default_text.isin(["0", "1"])

    reasons = []
    quarantine_mask = (
    exact_duplicate
    | blank_id
    | duplicate_id
    | age_bad
    | pay_bad
    | signup_bad
    | invalid_default
)
   for idx in frame.index[quarantine_mask]:
    why = []

    if blank_id.loc[idx]:
        why.append("blank_ID")

    if exact_duplicate.loc[idx]:
        why.append("exact_duplicate")

    if duplicate_id.loc[idx]:
        why.append("duplicate_ID")

    if age_bad.loc[idx]:
        why.append("invalid_AGE")

    if pay_bad.loc[idx]:
        why.append("invalid_PAY_0")

    if signup_bad.loc[idx]:
        why.append("invalid_signup_at")

    if invalid_default.loc[idx]:
        why.append("invalid_default_label")

    reasons.append((idx, ";".join(why)))

quarantine = frame.loc[quarantine_mask].copy()
reason_map = dict(reasons)
quarantine["reason"] = [reason_map[i] for i in quarantine.index]
clean = frame.loc[~quarantine_mask, original_columns].copy()
rows_after_quarantine = len(clean)
    # 欄位層級清理：可辨識的缺值標記轉為空值；不符合規格的欄位值
    # 設為缺值並記錄，不任意補值、不裁剪、不刪除整筆資料。
    defects = []

    def add_defect(column, mask, raw_values, action):
        count = int(mask.sum())
        if count:
            examples = raw_values[mask].value_counts().head(8).to_dict()
            defects.append({
                "column": column,
                "count": count,
                "examples": examples,
                "action": action
            })

    # ID：字串識別欄位，不轉數值；列級規則已隔離空值與重複/衝突。
    clean["ID"] = clean["ID"].astype("string").str.strip()

    # AGE：空白、unknown、-1 等非規格值不補猜，轉為缺值。
    age_raw = clean["AGE"].astype("string").str.strip()
    age_norm = age_raw.replace({"": pd.NA, "unknown": pd.NA, "UNKNOWN": pd.NA, "-1": pd.NA})
    age_num = pd.to_numeric(age_norm, errors="coerce")
    age_valid = age_num.notna() & (age_num % 1 == 0) & age_num.between(18, 100)
    age_invalid = age_raw.ne("") & ~age_valid
    add_defect("AGE", age_invalid, age_raw, "不符合 18–100 整數規格者轉為缺值；不補值")
    clean["AGE"] = age_num.where(age_valid, pd.NA).astype("Int64")

    # MARITAL_STATUS：只接受規格列出的三種小寫類別。
    marital_raw = clean["MARITAL_STATUS"].astype("string").str.strip()
    marital_valid = marital_raw.isin(["single", "married", "divorced"])
    marital_invalid = marital_raw.ne("") & ~marital_valid
    add_defect("MARITAL_STATUS", marital_invalid, marital_raw, "NULL、?? 或其他非規格類別轉為缺值")
    clean["MARITAL_STATUS"] = marital_raw.where(marital_valid, pd.NA).astype("string")

    # PAY_0：只接受 -2 至 9 的整數；例如 late 不擅自推測數值。
    pay, pay_invalid, pay_raw = clean_integer(clean["PAY_0"], -2, 9)
    add_defect("PAY_0", pay_invalid, pay_raw, "非整數或超出 -2–9 者轉為缺值；不猜測代碼")
    clean["PAY_0"] = pay

    # BILL_AMT1：規格未限制數值範圍；僅轉換可解析數字。
    bill_raw = clean["BILL_AMT1"].astype("string").str.strip()
    bill_norm = bill_raw.replace({"": pd.NA, "n/a": pd.NA, "N/A": pd.NA, "NULL": pd.NA})
    bill_num = pd.to_numeric(bill_norm, errors="coerce")
    bill_invalid = bill_raw.ne("") & bill_num.isna() & ~bill_raw.isin(["n/a", "N/A", "NULL"])
    add_defect("BILL_AMT1", bill_invalid, bill_raw, "非數值內容轉為缺值；規格未提供範圍，不做裁剪")
    clean["BILL_AMT1"] = bill_num.astype("Float64")

    # default：保留 0/1；空值允許，非空非法標籤已於列級隔離。
    clean["default"] = pd.to_numeric(clean["default"], errors="coerce").astype("Int64")

    # signup_at：明確格式解析並統一輸出 UTC；歧義日期不自行判讀。
    signup, signup_invalid, signup_raw = clean_signup_at(clean["signup_at"])
    add_defect("signup_at", signup_invalid, signup_raw, "非明確支援的 ISO-8601 時間格式轉為缺值；不猜測月日順序")
    clean["signup_at"] = signup.map(
        lambda x: x.strftime("%Y-%m-%dT%H:%M:%SZ") if pd.notna(x) else pd.NA
    ).astype("string")

    # LEAK_FUTURE_DEFAULT：依欄位規格驗證並保留；不作為本程式刪除欄位的理由。
    leak, leak_invalid, leak_raw = clean_integer(clean["LEAK_FUTURE_DEFAULT"], allowed_values=[0, 1])
    add_defect("LEAK_FUTURE_DEFAULT", leak_invalid, leak_raw, "非 0/1 值轉為缺值；欄位保留")
    clean["LEAK_FUTURE_DEFAULT"] = leak

    # 輸出前品質檢查。
    if not {"ID", "PAY_0", "default"}.issubset(clean.columns):
        raise AssertionError("輸出缺少必要欄位")
    if clean["ID"].isna().any() or clean["ID"].eq("").any() or clean["ID"].duplicated().any():
        raise AssertionError("清洗後 ID 仍有空值或重複")
    if not clean["AGE"].dropna().between(18, 100).all():
        raise AssertionError("AGE 範圍檢查失敗")
    if not clean["PAY_0"].dropna().between(-2, 9).all():
        raise AssertionError("PAY_0 範圍檢查失敗")
    if not clean["default"].dropna().isin([0, 1]).all():
        raise AssertionError("default 不是 0/1")
    if not clean["LEAK_FUTURE_DEFAULT"].dropna().isin([0, 1]).all():
        raise AssertionError("LEAK_FUTURE_DEFAULT 不是 0/1")
    if list(clean.columns) != original_columns:
        raise AssertionError("清洗資料欄位或欄位順序發生變更")
    if before_rows != len(clean) + len(quarantine):
        raise AssertionError("輸入筆數不等於清洗筆數加隔離筆數")

    clean.to_csv(OUTPUT / "credit-clean.csv", index=False, encoding="utf-8-sig")
    quarantine.to_csv(OUTPUT / "credit-quarantine.csv", index=False, encoding="utf-8-sig")

    # 每欄檢查決策表（包含不需處理或只做型別轉換的欄位）。
    decisions = [
        ("ID", "字串", "非空且不重複", "空白 ID 隔離；完全重複列保留第一筆、其餘隔離；同 ID 不同內容全部隔離；不改寫 ID"),
        ("AGE", "nullable 整數", "18–100", "空白/unknown/-1/非整數/超範圍轉缺值；不補值"),
        ("MARITAL_STATUS", "類別字串", "single/married/divorced", "僅保留三種合法值；NULL、?? 及其他值轉缺值"),
        ("PAY_0", "nullable 整數", "-2–9", "合法整數保留；late、非整數或超範圍轉缺值，不猜代碼"),
        ("BILL_AMT1", "nullable 數值", "規格未限制範圍", "數字轉數值；空白/n/a/NULL/非數值轉缺值；不裁剪"),
        ("default", "nullable 整數", "0/1", "0/1 保留；空白依規格作缺值；非空非法標籤列級隔離"),
        ("signup_at", "UTC 時間字串", "ISO-8601 UTC", "支援明確 Z 時間及明確時區偏移；統一 UTC；歧義日期轉缺值"),
        ("LEAK_FUTURE_DEFAULT", "nullable 整數", "0/1", "驗證並保留；非 0/1 轉缺值；提醒建模時注意未來資訊洩漏"),
    ]
    log_lines = [
        "# decision_log.md",
        "",
        "## 資料來源與原則",
        f"- 原始檔：`{SOURCE.name}`",
        f"- 原始筆數：{before_rows}",
        "- 以字串讀取原始 CSV，避免自動型別推斷或特殊缺值字串被改寫。",
        "- 不修改原始檔；不任意補值、不做 IQR 裁剪、不猜測代碼。",
        "- 空值依規格不視為違規，另行計算 missing_rate。",
        "",
        "## 逐欄檢查與決策",
        "| 欄位 | 輸出型別 | 規格/範圍 | 決策 |",
        "|---|---|---|---|",
    ]
    for row in decisions:
        log_lines.append("| " + " | ".join(row) + " |")
    log_lines += [
        "",
        "## 列級隔離規則",
        "- `blank_ID`：ID 空白，無法符合識別欄位規格。",
        "- `exact_duplicate`：所有原始欄位內容完全相同的重複列，只保留第一筆。",
        "- `conflicting_ID`：同一 ID 對應不同資料內容時，該 ID 的相關列全部隔離。",
        "- `invalid_default_label`：default 非空但不是 0/1，避免產生錯誤目標標籤。",
        "",
        "## 注意事項",
        "- `LEAK_FUTURE_DEFAULT` 依要求保留在輸出中，但名稱顯示可能含有未來結果資訊；建模時不可未經確認就當作一般特徵使用。",
        "- `signup_at` 的 `01/02/2024` 月日順序不明，不能安全轉成日期，因此轉為缺值並記錄。",
    ]
    (OUTPUT / "decision_log.md").write_text("\n".join(log_lines), encoding="utf-8")

    # QA 缺陷報告與 missing rate。
    qa_lines = [
        "# qa_defect_report.md",
        "",
        "欄位層級異常值會轉為缺值並保留資料列；列級隔離原因請見 `credit-quarantine.csv`。",
        "",
        "| 欄位 | 異常筆數 | 範例值 | 處理方式 |",
        "|---|---:|---|---|",
    ]
    for d in defects:
        qa_lines.append(
            f"| {d['column']} | {d['count']} | `{json.dumps(d['examples'], ensure_ascii=False)}` | {d['action']} |"
        )
    if not defects:
        qa_lines.append("| 無 | 0 | — | 未發現欄位層級異常 |")
    qa_lines += ["", "## 清洗後 missing_rate", "", "| 欄位 | 缺值數 | missing_rate |", "|---|---:|---:|"]
    missing_rates = {}
    for col in clean.columns:
        missing_count = int(clean[col].isna().sum())
        rate = missing_count / len(clean) if len(clean) else 0
        missing_rates[col] = {"missing_count": missing_count, "missing_rate": round(rate, 6)}
        qa_lines.append(f"| {col} | {missing_count} | {rate:.2%} |")
    (OUTPUT / "qa_defect_report.md").write_text("\n".join(qa_lines), encoding="utf-8")

    reason_counts = quarantine["reason"].value_counts().to_dict() if len(quarantine) else {}
    summary = {
        "source_file": SOURCE.name,
        "source_sha256": sha256(SOURCE),
        "rows_in": before_rows,
        "rows_out": len(clean),
        "quarantined_rows": len(quarantine),
        "quarantine_reasons": reason_counts,
        "field_defects": defects,
        "missing_rates_after_cleaning": missing_rates,
        "columns_preserved": list(clean.columns),
        "random_seed": RANDOM_SEED,
        "notes": [
            "Original source file was not modified.",
            "No statistical imputation or outlier clipping was performed.",
            "LEAK_FUTURE_DEFAULT was retained; review for target leakage before modeling."
        ]
    }
    (OUTPUT / "transformation_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    report = [
        "# transformation_report.md",
        "",
        f"- 輸入筆數：{before_rows}",
        f"- 清洗後筆數：{len(clean)}",
        f"- 隔離筆數：{len(quarantine)}",
        f"- 原始檔 SHA-256：`{summary['source_sha256']}`",
        "",
        "## 隔離原因",
    ]
    if reason_counts:
        report.extend([f"- {k}：{v} 筆（原因可能重疊）" for k, v in reason_counts.items()])
    else:
        report.append("- 無")
    report += [
        "",
        "## 欄位異常處理",
        "- 欄位層級的非法值依欄位規格轉為缺值，未任意補值。",
        "- 完整重複列只保留第一筆；被隔離的列保存在 `credit-quarantine.csv`。",
        "- 清洗後仍保留原始 8 個欄位與原始欄位順序。",
        "",
        "## 輸出檔案",
        "- `credit-clean.csv`：清洗後資料。",
        "- `credit-quarantine.csv`：隔離資料與原因。",
        "- `decision_log.md`：逐欄檢查與決策。",
        "- `qa_defect_report.md`：欄位異常與缺值率。",
        "- `transformation_summary.json`：筆數、雜湊與轉換摘要。",
    ]
    (OUTPUT / "transformation_report.md").write_text("\n".join(report), encoding="utf-8")

    print(json.dumps(summary, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
