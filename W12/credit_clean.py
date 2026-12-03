
import random
import numpy as np
import pandas as pd
from pathlib import Path
import hashlib
import json
import re

# 固定亂數種子，確保結果可重現
RANDOM_SEED = 42
random.seed(RANDOM_SEED)
np.random.seed(RANDOM_SEED)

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


def clean_integer(
    series,
    allowed_min=None,
    allowed_max=None,
    allowed_values=None
):
    raw = series.astype("string").str.strip()
    numeric = pd.to_numeric(
        raw.replace("", pd.NA),
        errors="coerce"
    )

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

    # 只接受 ISO-8601 UTC，必須以 Z 結尾
    utc_pattern = re.compile(
        r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$"
    )

    for value in raw:
        if value == "":
            result.append(pd.NaT)
            invalid.append(False)
            continue

        try:
            if utc_pattern.fullmatch(value):
                dt = pd.to_datetime(
                    value,
                    utc=True,
                    format="ISO8601",
                    errors="raise"
                )
                result.append(dt)
                invalid.append(False)
            else:
                raise ValueError("Invalid timestamp")

        except Exception:
            result.append(pd.NaT)
            invalid.append(True)

    out = pd.Series(
        result,
        index=series.index,
        dtype="datetime64[ns, UTC]"
    )

    return out, pd.Series(invalid, index=series.index), raw


def main():

    if not SOURCE.exists():
        raise FileNotFoundError(
            f"找不到 {SOURCE.name}。"
            "請將 credit-dirty.csv 與本程式放在同一資料夾。"
        )

    OUTPUT.mkdir(exist_ok=True)

    # 以字串讀取，避免自動轉型
    raw = pd.read_csv(
        SOURCE,
        dtype="string",
        keep_default_na=False
    )

    missing_columns = sorted(set(REQUIRED) - set(raw.columns))

    if missing_columns:
        raise ValueError(f"缺少規格必要欄位：{missing_columns}")

    original_columns = list(raw.columns)
    before_rows = len(raw)

    frame = raw.copy()

    for col in frame.columns:
        frame[col] = frame[col].astype("string").str.strip()

    frame.insert(
        0,
        "source_row",
        range(2, before_rows + 2)
    )

    # =====================================
    # 1. AGE 檢查：必須是 18–100 的整數
    # =====================================

    age_raw = frame["AGE"].astype("string").str.strip()
    age_num = pd.to_numeric(age_raw, errors="coerce")

    age_bad = (
        age_raw.ne("")
        & (
            age_num.isna()
            | (age_num % 1 != 0)
            | ~age_num.between(18, 100)
        )
    ).fillna(False)

    # =====================================
    # 2. PAY_0 檢查：必須是 -2–9 的整數
    # =====================================

    pay_raw = frame["PAY_0"].astype("string").str.strip()
    pay_num = pd.to_numeric(pay_raw, errors="coerce")

    pay_bad = (
        pay_raw.ne("")
        & (
            pay_num.isna()
            | (pay_num % 1 != 0)
            | ~pay_num.between(-2, 9)
        )
    ).fillna(False)

    # =====================================
    # 3. signup_at 檢查：只接受 ISO-8601 UTC Z
    # =====================================

    signup_raw = frame["signup_at"].astype("string").str.strip()

    signup_format_ok = signup_raw.str.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z"
    ).fillna(False)

    signup_parse_ok = pd.Series(
        False,
        index=frame.index,
        dtype=bool
    )

    signup_parse_ok.loc[signup_format_ok] = (
        pd.to_datetime(
            signup_raw.loc[signup_format_ok],
            format="ISO8601",
            utc=True,
            errors="coerce"
        ).notna()
    )

    signup_bad = (
        signup_raw.ne("") & ~signup_parse_ok
    )

    # =====================================
    # 4. ID 檢查：空白及重複 ID 全部隔離
    # =====================================

    blank_id = frame["ID"].eq("")

    duplicate_id = (
        frame["ID"].ne("")
        & frame["ID"].duplicated(keep=False)
    )

    # 完全重複資料列
    exact_duplicate = frame[
        original_columns
    ].duplicated(keep="first")

    # =====================================
    # 5. default 檢查：只能是 0 或 1
    # =====================================

    default_text = frame["default"].astype("string").str.strip()

    invalid_default = (
        default_text.ne("")
        & ~default_text.isin(["0", "1"])
    )

    # =====================================
    # 6. 建立隔離條件
    # =====================================

    quarantine_mask = (
        exact_duplicate
        | blank_id
        | duplicate_id
        | age_bad
        | pay_bad
        | signup_bad
        | invalid_default
    )

    # =====================================
    # 7. 記錄隔離原因
    # =====================================

    reasons = []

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

    # =====================================
    # 8. 產生隔離資料與清洗資料
    # =====================================

    quarantine = frame.loc[quarantine_mask].copy()

    reason_map = dict(reasons)

    quarantine["reason"] = [
        reason_map[i] for i in quarantine.index
    ]

    clean = frame.loc[
        ~quarantine_mask,
        original_columns
    ].copy()

    rows_after_quarantine = len(clean)

    # =====================================
    # 9. 欄位層級清理
    # =====================================

    defects = []

    def add_defect(column, mask, raw_values, action):

        count = int(mask.sum())

        if count:
            examples = (
                raw_values[mask]
                .value_counts()
                .head(8)
                .to_dict()
            )

            defects.append({
                "column": column,
                "count": count,
                "examples": examples,
                "action": action
            })

    # ID
    clean["ID"] = (
        clean["ID"]
        .astype("string")
        .str.strip()
    )

    # AGE
    age_raw = clean["AGE"].astype("string").str.strip()

    age_norm = age_raw.replace({
        "": pd.NA,
        "unknown": pd.NA,
        "UNKNOWN": pd.NA,
        "-1": pd.NA
    })

    age_num = pd.to_numeric(
        age_norm,
        errors="coerce"
    )

    age_valid = (
        age_num.notna()
        & (age_num % 1 == 0)
        & age_num.between(18, 100)
    )

    age_invalid = age_raw.ne("") & ~age_valid

    add_defect(
        "AGE",
        age_invalid,
        age_raw,
        "不符合 18–100 整數規格者轉為缺值"
    )

    clean["AGE"] = (
        age_num.where(age_valid, pd.NA)
        .astype("Int64")
    )

    # MARITAL_STATUS
    marital_raw = (
        clean["MARITAL_STATUS"]
        .astype("string")
        .str.strip()
    )

    marital_valid = marital_raw.isin([
        "single",
        "married",
        "divorced"
    ])

    marital_invalid = (
        marital_raw.ne("") & ~marital_valid
    )

    add_defect(
        "MARITAL_STATUS",
        marital_invalid,
        marital_raw,
        "非 single、married、divorced 的值轉為缺值"
    )

    clean["MARITAL_STATUS"] = (
        marital_raw.where(marital_valid, pd.NA)
        .astype("string")
    )

    # PAY_0
    pay, pay_invalid, pay_raw = clean_integer(
        clean["PAY_0"],
        allowed_min=-2,
        allowed_max=9
    )

    add_defect(
        "PAY_0",
        pay_invalid,
        pay_raw,
        "非整數或超出 -2–9 者轉為缺值"
    )

    clean["PAY_0"] = pay

    # BILL_AMT1
    bill_raw = (
        clean["BILL_AMT1"]
        .astype("string")
        .str.strip()
    )

    bill_norm = bill_raw.replace({
        "": pd.NA,
        "n/a": pd.NA,
        "N/A": pd.NA,
        "NULL": pd.NA
    })

    bill_num = pd.to_numeric(
        bill_norm,
        errors="coerce"
    )

    bill_invalid = (
        bill_raw.ne("")
        & bill_num.isna()
        & ~bill_raw.isin(["n/a", "N/A", "NULL"])
    )

    add_defect(
        "BILL_AMT1",
        bill_invalid,
        bill_raw,
        "非數值內容轉為缺值"
    )

    clean["BILL_AMT1"] = bill_num.astype("Float64")

    # default
    clean["default"] = (
        pd.to_numeric(
            clean["default"].replace("", pd.NA),
            errors="coerce"
        )
        .astype("Int64")
    )

    # signup_at
    signup, signup_invalid, signup_raw = clean_signup_at(
        clean["signup_at"]
    )

    add_defect(
        "signup_at",
        signup_invalid,
        signup_raw,
        "非有效 ISO-8601 UTC Z 格式轉為缺值"
    )

    clean["signup_at"] = signup.map(
        lambda x: (
            x.strftime("%Y-%m-%dT%H:%M:%SZ")
            if pd.notna(x)
            else pd.NA
        )
    ).astype("string")

    # LEAK_FUTURE_DEFAULT
    leak, leak_invalid, leak_raw = clean_integer(
        clean["LEAK_FUTURE_DEFAULT"],
        allowed_values=[0, 1]
    )

    add_defect(
        "LEAK_FUTURE_DEFAULT",
        leak_invalid,
        leak_raw,
        "非 0/1 值轉為缺值"
    )

    clean["LEAK_FUTURE_DEFAULT"] = leak

    # =====================================
    # 10. 輸出前品質檢查
    # =====================================

    if clean["ID"].isna().any():
        raise AssertionError("ID 存在空值")

    if clean["ID"].eq("").any():
        raise AssertionError("ID 存在空白")

    if clean["ID"].duplicated().any():
        raise AssertionError("ID 存在重複")

    if not clean["AGE"].dropna().between(18, 100).all():
        raise AssertionError("AGE 範圍檢查失敗")

    if not clean["PAY_0"].dropna().between(-2, 9).all():
        raise AssertionError("PAY_0 範圍檢查失敗")

    if not clean["default"].dropna().isin([0, 1]).all():
        raise AssertionError("default 不是 0/1")

    if not clean["LEAK_FUTURE_DEFAULT"].dropna().isin([0, 1]).all():
        raise AssertionError("LEAK_FUTURE_DEFAULT 不是 0/1")

    if not clean["signup_at"].dropna().str.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"
    ).all():
        raise AssertionError("signup_at 格式檢查失敗")

    if list(clean.columns) != original_columns:
        raise AssertionError("欄位或欄位順序發生變更")

    if before_rows != len(clean) + len(quarantine):
        raise AssertionError("輸入筆數與清洗、隔離筆數不一致")

    # =====================================
    # 11. 輸出 CSV
    # =====================================

    clean.to_csv(
        OUTPUT / "credit-clean.csv",
        index=False,
        encoding="utf-8-sig"
    )

    quarantine.to_csv(
        OUTPUT / "credit-quarantine.csv",
        index=False,
        encoding="utf-8-sig"
    )

    # =====================================
    # 12. decision_log.md
    # =====================================

    decisions = [
        (
            "ID",
            "字串",
            "非空且不重複",
            "空白 ID 及所有重複 ID 的資料列全部隔離"
        ),
        (
            "AGE",
            "nullable 整數",
            "18–100",
            "非整數或超出範圍的資料列隔離"
        ),
        (
            "MARITAL_STATUS",
            "類別字串",
            "single/married/divorced",
            "只保留三種合法類別"
        ),
        (
            "PAY_0",
            "nullable 整數",
            "-2–9",
            "非整數或超出範圍的資料列隔離"
        ),
        (
            "BILL_AMT1",
            "nullable 數值",
            "規格未限制範圍",
            "可解析數字轉為數值，其他內容轉為缺值"
        ),
        (
            "default",
            "nullable 整數",
            "0/1",
            "保留 0/1，非空非法標籤的資料列隔離"
        ),
        (
            "signup_at",
            "UTC 時間字串",
            "ISO-8601 UTC Z 格式",
            "只接受有效且以 Z 結尾的時間格式"
        ),
        (
            "LEAK_FUTURE_DEFAULT",
            "nullable 整數",
            "0/1",
            "非 0/1 值轉為缺值，欄位保留"
        )
    ]

    log_lines = [
        "# decision_log.md",
        "",
        "## 資料來源與原則",
        f"- 原始檔：`{SOURCE.name}`",
        f"- 原始筆數：{before_rows}",
        "- 以字串讀取原始 CSV。",
        "- 不修改原始檔。",
        "- 不任意補值、不做 IQR 裁剪、不猜測代碼。",
        "",
        "## 逐欄檢查與決策",
        "| 欄位 | 輸出型別 | 規格/範圍 | 決策 |",
        "|---|---|---|---|"
    ]

    for row in decisions:
        log_lines.append("| " + " | ".join(row) + " |")

    log_lines += [
        "",
        "## 列級隔離規則",
        "- `blank_ID`：ID 空白，整列隔離。",
        "- `duplicate_ID`：同一 ID 出現多次，相關資料列全部隔離。",
        "- `exact_duplicate`：完全重複資料列隔離。",
        "- `invalid_AGE`：AGE 非整數或不在 18–100 範圍內。",
        "- `invalid_PAY_0`：PAY_0 非整數或不在 -2–9 範圍內。",
        "- `invalid_signup_at`：signup_at 非有效 ISO-8601 UTC Z 格式。",
        "- `invalid_default_label`：default 非空但不是 0/1。",
        "",
        "## 注意事項",
        "- LEAK_FUTURE_DEFAULT 保留在輸出中。",
        "- 建模時應注意未來資訊洩漏問題。",
        "- signup_at 不接受日期順序不明或非 Z 結尾的時間格式。"
    ]

    (OUTPUT / "decision_log.md").write_text(
        "\n".join(log_lines),
        encoding="utf-8"
    )

    # =====================================
    # 13. qa_defect_report.md
    # =====================================

    qa_lines = [
        "# qa_defect_report.md",
        "",
        "## 原始資料列級異常",
        "",
        "| 異常項目 | 異常筆數 |",
        "|---|---:|",
        f"| AGE 不符合 18–100 整數規格 | {int(age_bad.sum())} |",
        f"| PAY_0 不符合 -2–9 整數規格 | {int(pay_bad.sum())} |",
        f"| signup_at 不符合 ISO-8601 UTC Z 格式 | {int(signup_bad.sum())} |",
        f"| 空白 ID | {int(blank_id.sum())} |",
        f"| 重複 ID 涉及資料列 | {int(duplicate_id.sum())} |",
        f"| 完全重複列（非首次出現） | {int(exact_duplicate.sum())} |",
        f"| 非法 default 標籤 | {int(invalid_default.sum())} |",
        "",
        "以上異常筆數可能重疊，不可直接相加作為隔離總筆數。",
        "",
        "## 清洗後欄位異常",
        "",
        "| 欄位 | 異常筆數 | 範例值 | 處理方式 |",
        "|---|---:|---|---|"
    ]

    for d in defects:
        qa_lines.append(
            f"| {d['column']} | {d['count']} | "
            f"`{json.dumps(d['examples'], ensure_ascii=False)}` | "
            f"{d['action']} |"
        )

    if not defects:
        qa_lines.append(
            "| 無 | 0 | — | 未發現清洗後欄位異常 |"
        )

    qa_lines += [
        "",
        "## 清洗後 missing_rate",
        "",
        "| 欄位 | 缺值數 | missing_rate |",
        "|---|---:|---:|"
    ]

    missing_rates = {}

    for col in clean.columns:
        missing_count = int(clean[col].isna().sum())

        rate = (
            missing_count / len(clean)
            if len(clean)
            else 0
        )

        missing_rates[col] = {
            "missing_count": missing_count,
            "missing_rate": round(rate, 6)
        }

        qa_lines.append(
            f"| {col} | {missing_count} | {rate:.2%} |"
        )

    # 放在 repository 根目錄
    (BASE / "qa_defect_report.md").write_text(
        "\n".join(qa_lines),
        encoding="utf-8"
    )

    # =====================================
    # 14. transformation_summary.json
    # =====================================

    reason_counts = (
        quarantine["reason"].value_counts().to_dict()
        if len(quarantine)
        else {}
    )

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
            "Duplicate IDs and blank IDs were quarantined.",
            "Invalid AGE, PAY_0 and signup_at rows were quarantined.",
            "LEAK_FUTURE_DEFAULT was retained."
        ]
    }

    (OUTPUT / "transformation_summary.json").write_text(
        json.dumps(
            summary,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    # =====================================
    # 15. transformation_report.md
    # =====================================

    report = [
        "# transformation_report.md",
        "",
        f"- 輸入筆數：{before_rows}",
        f"- 清洗後筆數：{len(clean)}",
        f"- 隔離筆數：{len(quarantine)}",
        f"- 原始檔 SHA-256：`{summary['source_sha256']}`",
        "",
        "## 隔離原因"
    ]

    if reason_counts:
        report.extend([
            f"- {k}：{v} 筆（原因可能重疊）"
            for k, v in reason_counts.items()
        ])
    else:
        report.append("- 無")

    report += [
        "",
        "## 欄位異常處理",
        "- 不符合 AGE、PAY_0、signup_at 規格的資料列已隔離。",
        "- 空白及重複 ID 的資料列已隔離。",
        "- 完全重複列已隔離。",
        "- 清洗後保留原始欄位與欄位順序。",
        "",
        "## 輸出檔案",
        "- `credit-clean.csv`：清洗後資料。",
        "- `credit-quarantine.csv`：隔離資料與原因。",
        "- `decision_log.md`：逐欄檢查與決策。",
        "- `qa_defect_report.md`：欄位異常與缺值率。",
        "- `transformation_summary.json`：轉換摘要。"
    ]

    (OUTPUT / "transformation_report.md").write_text(
        "\n".join(report),
        encoding="utf-8"
    )

    print(
        json.dumps(
            summary,
            ensure_ascii=False,
            indent=2
        )
    )


if __name__ == "__main__":
    main()
