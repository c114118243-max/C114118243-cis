from pathlib import Path
import hashlib
import json
import pandas as pd
import numpy as np

RANDOM_SEED = 42
np.random.seed(RANDOM_SEED)

SOURCE = Path("credit-dirty.csv")
OUTPUT = Path("credit_output")
CLEAN_FILE = OUTPUT / "credit-clean.csv"
QUARANTINE_FILE = OUTPUT / "credit-quarantine.csv"
DECISION_LOG = OUTPUT / "decision_log.md"

REQUIRED = ["ID", "PAY_0", "default"]
ALLOWED_MARITAL_STATUS = {"single", "married", "divorced"}


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def missing_mask(series):
    """將真正的 NA 與空白字串都視為缺值。"""
    return series.isna() | series.astype("string").str.strip().eq("")


def add_check(log_rows, column, data_type, checks, result, action):
    log_rows.append({
        "欄位": column,
        "預期型別": data_type,
        "檢查項目": checks,
        "檢查結果": result,
        "處理方式": action,
    })


def main():
    OUTPUT.mkdir(exist_ok=True)

    if not SOURCE.exists():
        raise FileNotFoundError(f"找不到來源檔案：{SOURCE}")

    # 先以字串讀取，避免 pandas 自動轉型掩蓋原始格式問題。
    df = pd.read_csv(SOURCE, dtype="string", keep_default_na=False)
    missing_columns = sorted(set(REQUIRED) - set(df.columns))
    if missing_columns:
        raise ValueError(f"來源檔缺少必要欄位：{missing_columns}")

    before = len(df)
    original_columns = list(df.columns)
    df["source_row"] = range(2, before + 2)

    # 空白字串統一視為缺值；規格允許缺值，之後會統計 missing_rate。
    for column in original_columns:
        blank = df[column].astype("string").str.strip().eq("")
        df.loc[blank, column] = pd.NA

    missing_rates = {
        column: round(float(df[column].isna().mean()), 4) if before else 0.0
        for column in original_columns
    }

    quarantine_reasons = pd.Series("", index=df.index, dtype="string")
    duplicate = df[original_columns].duplicated(keep="first")
    quarantine_reasons.loc[duplicate] = "exact_duplicate"

    def mark_invalid(mask, reason):
        available = mask.fillna(False) & quarantine_reasons.eq("")
        quarantine_reasons.loc[available] = reason

    # ID：必須非空且唯一。完全重複列已先標記，剩餘重複 ID 全部隔離。
    id_missing = df["ID"].isna()
    mark_invalid(id_missing, "missing_ID")
    duplicate_id = df["ID"].notna() & df["ID"].duplicated(keep=False)
    mark_invalid(duplicate_id, "duplicate_ID")

    # MARITAL_STATUS：去除前後空白並統一小寫；缺值允許。
    if "MARITAL_STATUS" in df.columns:
        df["MARITAL_STATUS"] = df["MARITAL_STATUS"].astype("string").str.strip().str.lower()
        marital_invalid = (
            df["MARITAL_STATUS"].notna()
            & ~df["MARITAL_STATUS"].isin(ALLOWED_MARITAL_STATUS)
        )
        mark_invalid(marital_invalid, "invalid_MARITAL_STATUS")

    # 整數欄位：AGE、PAY_0、default、LEAK_FUTURE_DEFAULT。
    integer_specs = {
        "AGE": (18, 100),
        "PAY_0": (-2, 9),
        "default": (0, 1),
        "LEAK_FUTURE_DEFAULT": (0, 1),
    }
    for column, (minimum, maximum) in integer_specs.items():
        if column not in df.columns:
            continue
        raw = df[column]
        numeric = pd.to_numeric(raw, errors="coerce")
        invalid_format = raw.notna() & numeric.isna()
        invalid_fraction = numeric.notna() & (numeric % 1 != 0)
        invalid_range = numeric.notna() & (
            (numeric < minimum) | (numeric > maximum)
        )
        mark_invalid(invalid_format, f"invalid_{column}_format")
        mark_invalid(invalid_fraction, f"non_integer_{column}")
        mark_invalid(invalid_range, f"out_of_range_{column}")
        df[column] = numeric.astype("Int64")

    # BILL_AMT1：數值欄位，不額外設定未提供的上下限。
    if "BILL_AMT1" in df.columns:
        raw = df["BILL_AMT1"]
        numeric = pd.to_numeric(raw, errors="coerce")
        invalid_format = raw.notna() & numeric.isna()
        mark_invalid(invalid_format, "invalid_BILL_AMT1_format")
        df["BILL_AMT1"] = numeric

    # signup_at：必須可解析為 ISO-8601 時間，並轉成 UTC。
    if "signup_at" in df.columns:
        raw = df["signup_at"]
        parsed = pd.to_datetime(raw, errors="coerce", utc=True)
        invalid_date = raw.notna() & parsed.isna()
        mark_invalid(invalid_date, "invalid_signup_at")
        df["signup_at"] = parsed

    # 組成隔離資料與清洗資料；所有被隔離列都會保留原因。
    quarantined_mask = quarantine_reasons.ne("")
    quarantine = df.loc[quarantined_mask].copy()
    quarantine["reason"] = quarantine_reasons.loc[quarantined_mask]
    clean = df.loc[~quarantined_mask].copy()

    # 依規格確認輸出必要欄位仍存在。
    if not set(REQUIRED).issubset(clean.columns):
        raise AssertionError("清洗後資料缺少 ID、PAY_0 或 default。")

    # 檢查清洗結果的 ID 唯一性及必要代碼範圍。
    if clean["ID"].isna().any() or clean["ID"].duplicated().any():
        raise AssertionError("清洗後 ID 仍有空值或重複。")
    if not clean["PAY_0"].dropna().between(-2, 9).all():
        raise AssertionError("清洗後 PAY_0 超出 -2 至 9。")
    if not clean["default"].dropna().isin([0, 1]).all():
        raise AssertionError("清洗後 default 不符合 0/1。")

    assert before == len(clean) + len(quarantine)

    # 產生 decision_log.md：每個來源欄位都列出檢查與處理決策。
    log_rows = []
    for column in original_columns:
        if column == "ID":
            add_check(log_rows, column, "字串", "缺值、唯一性",
                      f"missing_rate={missing_rates[column]:.4f}；已檢查空值與重複值",
                      "空白 ID 與重複 ID 資料列隔離；完全重複列另以 exact_duplicate 隔離")
        elif column == "AGE":
            add_check(log_rows, column, "整數", "缺值、整數格式、18–100 範圍",
                      f"missing_rate={missing_rates[column]:.4f}；已檢查格式與範圍",
                      "合法值轉為 Int64；非整數、格式錯誤或超出範圍的資料列隔離")
        elif column == "MARITAL_STATUS":
            add_check(log_rows, column, "類別", "缺值、類別一致性",
                      f"missing_rate={missing_rates[column]:.4f}；合法值為 single/married/divorced",
                      "去除前後空白並轉小寫；不在允許類別中的資料列隔離")
        elif column == "PAY_0":
            add_check(log_rows, column, "整數", "缺值、整數格式、-2–9 範圍",
                      f"missing_rate={missing_rates[column]:.4f}；已檢查格式與範圍",
                      "合法值轉為 Int64；非整數、格式錯誤或超出範圍的資料列隔離")
        elif column == "BILL_AMT1":
            add_check(log_rows, column, "數值", "缺值、數值格式",
                      f"missing_rate={missing_rates[column]:.4f}；規格未提供數值上下限",
                      "合法值轉為數值；無法轉換的資料列隔離，不自行設定範圍")
        elif column == "default":
            add_check(log_rows, column, "整數 0/1", "缺值、整數格式、0/1 範圍",
                      f"missing_rate={missing_rates[column]:.4f}；已檢查格式與 0/1",
                      "合法值轉為 Int64；非整數、格式錯誤或非 0/1 的資料列隔離")
        elif column == "signup_at":
            add_check(log_rows, column, "ISO-8601 UTC 時間", "缺值、時間格式、時區",
                      f"missing_rate={missing_rates[column]:.4f}；已檢查可解析性",
                      "可解析時間轉為 UTC；無法解析的非空資料列隔離")
        elif column == "LEAK_FUTURE_DEFAULT":
            add_check(log_rows, column, "整數 0/1", "缺值、整數格式、0/1 範圍",
                      f"missing_rate={missing_rates[column]:.4f}；已檢查格式與 0/1",
                      "合法值轉為 Int64；保留欄位；非整數、格式錯誤或非 0/1 的資料列隔離")
        else:
            add_check(log_rows, column, "未提供欄位規格", "缺值與欄位存在性",
                      f"missing_rate={missing_rates[column]:.4f}；保留原欄位",
                      "不擅自改變內容或刪除欄位")

    decision_table = pd.DataFrame(log_rows)
    reasons = quarantine["reason"].value_counts().to_dict() if len(quarantine) else {}
    with DECISION_LOG.open("w", encoding="utf-8") as file:
        file.write("# decision_log.md\n\n")
        file.write("## 欄位檢查與清洗決策\n\n")
        file.write(decision_table.to_markdown(index=False))
        file.write("\n\n## 資料列處理摘要\n\n")
        file.write(f"- 輸入筆數：{before}\n")
        file.write(f"- 清洗後筆數：{len(clean)}\n")
        file.write(f"- 隔離筆數：{len(quarantine)}\n")
        file.write(f"- 隔離原因統計：`{json.dumps(reasons, ensure_ascii=False)}`\n")
        file.write("- 空值依欄位規格保留，並以 missing_rate 統計；不因空值單獨隔離。\n")
        file.write("- LEAK_FUTURE_DEFAULT 依要求保留欄位，未自行刪除。\n")

    clean.drop(columns=["source_row"]).to_csv(CLEAN_FILE, index=False)
    quarantine.drop(columns=["source_row"]).to_csv(QUARANTINE_FILE, index=False)

    summary = {
        "source_sha256": sha256(SOURCE),
        "rows_in": before,
        "rows_out": len(clean),
        "quarantined": len(quarantine),
        "reasons": reasons,
        "missing_rate": missing_rates,
        "output_files": [str(CLEAN_FILE), str(QUARANTINE_FILE), str(DECISION_LOG)],
    }
    (OUTPUT / "transformation_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
