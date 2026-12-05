"""SQLite 저장/조회. 데이터셋 ID와 분석 기간으로 데이터를 구분한다."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS datasets (
    dataset_id TEXT PRIMARY KEY,
    source_file TEXT,
    file_sha256 TEXT,
    ingested_at TEXT,
    row_count INTEGER,
    date_min TEXT,
    date_max TEXT,
    platform_default TEXT,
    available_columns TEXT,   -- JSON 배열
    mapping TEXT,             -- JSON 객체 (원본 -> 표준)
    validation TEXT           -- JSON 검증 리포트
);
CREATE TABLE IF NOT EXISTS campaign_data (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id TEXT NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
    date TEXT,
    campaign_name TEXT,
    platform TEXT,
    ad_group TEXT,
    ad_name TEXT,
    impressions REAL,
    clicks REAL,
    ad_spend REAL,
    conversions REAL,
    revenue REAL,
    budget REAL,
    dims TEXT                 -- JSON 객체: 분석 구분 컬럼 (국가·목표 등) {원본 컬럼명: 값}
);
CREATE INDEX IF NOT EXISTS idx_cd_ds_date ON campaign_data(dataset_id, date);
CREATE INDEX IF NOT EXISTS idx_cd_ds_campaign ON campaign_data(dataset_id, campaign_name);

-- 캠페인별 예산 (budgets.csv). month가 NULL이면 데이터셋 전체 기간 예산
CREATE TABLE IF NOT EXISTS budgets (
    dataset_id TEXT,
    campaign_name TEXT NOT NULL,
    month TEXT,
    budget REAL NOT NULL
);

-- Google Sheets 기록 이력
CREATE TABLE IF NOT EXISTS sheet_tabs (
    spreadsheet_id TEXT, tab TEXT, sheet_id INTEGER, next_row INTEGER DEFAULT 1,
    PRIMARY KEY (spreadsheet_id, tab)
);
CREATE TABLE IF NOT EXISTS sheet_sync (
    spreadsheet_id TEXT, tab TEXT, dataset_id TEXT, key TEXT, start_row INTEGER, end_row INTEGER, synced_at TEXT
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);

-- SQLite MCP로 자유 질의할 때 쓰는 뷰: NULLIF로 0 나누기를 막고, 분모 컬럼이 없으면 NULL
CREATE VIEW IF NOT EXISTS v_campaign_summary AS
SELECT dataset_id, campaign_name, platform,
       MIN(date) AS date_min, MAX(date) AS date_max,
       SUM(impressions) AS impressions, SUM(clicks) AS clicks, SUM(ad_spend) AS ad_spend,
       SUM(conversions) AS conversions, SUM(revenue) AS revenue,
       ROUND(SUM(revenue) * 100.0 / NULLIF(SUM(ad_spend), 0), 1) AS roas_pct,
       ROUND(SUM(ad_spend) / NULLIF(SUM(conversions), 0), 2) AS cpa,
       ROUND(SUM(clicks) * 100.0 / NULLIF(SUM(impressions), 0), 2) AS ctr_pct,
       ROUND(SUM(ad_spend) / NULLIF(SUM(clicks), 0), 2) AS cpc,
       ROUND(SUM(conversions) * 100.0 / NULLIF(SUM(clicks), 0), 2) AS cvr_pct
FROM campaign_data GROUP BY dataset_id, campaign_name, platform;

CREATE VIEW IF NOT EXISTS v_monthly AS
SELECT dataset_id, substr(date, 1, 7) AS month, campaign_name,
       SUM(ad_spend) AS ad_spend, SUM(revenue) AS revenue, SUM(conversions) AS conversions,
       SUM(clicks) AS clicks, SUM(impressions) AS impressions,
       ROUND(SUM(revenue) * 100.0 / NULLIF(SUM(ad_spend), 0), 1) AS roas_pct,
       ROUND(SUM(ad_spend) / NULLIF(SUM(conversions), 0), 2) AS cpa
FROM campaign_data WHERE date IS NOT NULL GROUP BY dataset_id, month, campaign_name;
"""

DIM_PREFIX = "dim:"   # 분석 구분 컬럼 접두어 (validate.DIM_PREFIX와 같음)
STD_COLS = ["date", "campaign_name", "platform", "ad_group", "ad_name", "impressions", "clicks",
            "ad_spend", "conversions", "revenue", "budget"]


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    p = Path(db_path or config.DB_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p)
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(campaign_data)")}
    for col in ("dims", "ad_name"):   # 이전 버전 DB 마이그레이션
        if col not in cols:
            con.execute(f"ALTER TABLE campaign_data ADD COLUMN {col} TEXT")
    return con


def make_dataset_id(source_file: str, sha: str) -> str:
    stem = re.sub(r"[^0-9a-zA-Z]+", "_", Path(source_file).stem).strip("_").lower()[:30] or "dataset"
    return f"{stem}_{sha[:8]}"


def find_by_sha(con: sqlite3.Connection, sha: str) -> str | None:
    row = con.execute("SELECT dataset_id FROM datasets WHERE file_sha256 = ?", (sha,)).fetchone()
    return row[0] if row else None


def overlap_with_existing(con: sqlite3.Connection, df: pd.DataFrame, exclude: str | None = None) -> list[dict]:
    """다른 데이터셋에 같은 날짜+캠페인 데이터가 이미 있는지 확인 (중복 업로드 탐지)."""
    if not {"date", "campaign_name"} <= set(df.columns) or df["date"].isna().all():
        return []
    keys = df[["date", "campaign_name"]].dropna().drop_duplicates()
    keys = keys.assign(date=keys["date"].dt.strftime("%Y-%m-%d"))
    existing = pd.read_sql(
        "SELECT dataset_id, date, campaign_name, COUNT(*) AS n FROM campaign_data "
        "WHERE date BETWEEN ? AND ? GROUP BY dataset_id, date, campaign_name",
        con, params=(keys["date"].min(), keys["date"].max()))
    if exclude:
        existing = existing[existing["dataset_id"] != exclude]
    m = existing.merge(keys, on=["date", "campaign_name"])
    if m.empty:
        return []
    return (m.groupby("dataset_id").agg(rows=("n", "sum"), date_min=("date", "min"), date_max=("date", "max"))
            .reset_index().to_dict(orient="records"))


def save_dataset(con: sqlite3.Connection, df: pd.DataFrame, *, dataset_id: str, source_file: str, sha: str,
                 mapping: dict, validation: dict, platform_default: str | None = None, replace: bool = False) -> None:
    if replace:
        delete_dataset(con, dataset_id)
    out = df.copy()
    for c in STD_COLS:
        if c not in out.columns:
            out[c] = None
    if out["date"].notna().any():
        out["date"] = out["date"].dt.strftime("%Y-%m-%d")
    dim_cols = [c for c in out.columns if str(c).startswith(DIM_PREFIX)]
    dims_json = None
    if dim_cols:
        d = out[dim_cols].astype(object).where(out[dim_cols].notna(), None)
        d.columns = [c[len(DIM_PREFIX):] for c in dim_cols]
        dims_json = [json.dumps(r, ensure_ascii=False) for r in d.to_dict(orient="records")]
    out = out[STD_COLS].astype(object).where(out[STD_COLS].notna(), None)
    out["dims"] = dims_json
    out.insert(0, "dataset_id", dataset_id)
    with con:
        con.execute(
            "INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (dataset_id, source_file, sha, datetime.now().isoformat(timespec="seconds"), len(out),
             validation.get("date_min"), validation.get("date_max"), platform_default,
             json.dumps(validation.get("available_columns", []), ensure_ascii=False),
             json.dumps(mapping, ensure_ascii=False), json.dumps(validation, ensure_ascii=False, default=str)))
        con.executemany(
            f"INSERT INTO campaign_data (dataset_id, {', '.join(STD_COLS)}, dims) VALUES ({', '.join('?' * (len(STD_COLS) + 2))})",
            out.itertuples(index=False, name=None))


def delete_dataset(con: sqlite3.Connection, dataset_id: str) -> int:
    with con:
        n = con.execute("DELETE FROM campaign_data WHERE dataset_id = ?", (dataset_id,)).rowcount
        con.execute("DELETE FROM datasets WHERE dataset_id = ?", (dataset_id,))
        con.execute("DELETE FROM budgets WHERE dataset_id = ?", (dataset_id,))
    return n


def list_datasets(con: sqlite3.Connection) -> list[dict]:
    cur = con.execute("SELECT dataset_id, source_file, ingested_at, row_count, date_min, date_max, available_columns "
                      "FROM datasets ORDER BY ingested_at DESC, rowid DESC")
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    for r in rows:
        r["available_columns"] = json.loads(r["available_columns"] or "[]")
    return rows


def get_dataset(con: sqlite3.Connection, dataset_id: str | None = None) -> dict:
    """dataset_id가 없으면 가장 최근 데이터셋."""
    ds = list_datasets(con)
    if not ds:
        raise LookupError("저장된 데이터셋이 없습니다. 먼저 CSV를 적재하세요.")
    if dataset_id in (None, "", "latest"):
        return ds[0]
    for d in ds:
        if d["dataset_id"] == dataset_id:
            return d
    raise LookupError(f"데이터셋을 찾을 수 없습니다: {dataset_id}")


def load_frame(con: sqlite3.Connection, dataset_ids: list[str] | str) -> pd.DataFrame:
    ids = [dataset_ids] if isinstance(dataset_ids, str) else list(dataset_ids)
    df = pd.read_sql(f"SELECT * FROM campaign_data WHERE dataset_id IN ({','.join('?' * len(ids))})", con, params=ids)
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    if "dims" in df.columns:
        has = df["dims"].notna()
        if has.any():
            d = pd.DataFrame([json.loads(x) for x in df.loc[has, "dims"]], index=df.index[has])
            d.columns = [DIM_PREFIX + c for c in d.columns]
            df = df.join(d)
        df = df.drop(columns=["dims"])
    return df


def available_columns(con: sqlite3.Connection, dataset_ids: list[str] | str) -> set[str]:
    ids = [dataset_ids] if isinstance(dataset_ids, str) else list(dataset_ids)
    cols: set[str] | None = None
    for i in ids:
        c = set(get_dataset(con, i)["available_columns"])
        cols = c if cols is None else cols & c   # 여러 데이터셋 합치면 공통 컬럼만 신뢰
    return cols or set()


def import_budgets(con: sqlite3.Connection, df: pd.DataFrame, dataset_id: str | None) -> int:
    with con:
        con.execute("DELETE FROM budgets WHERE dataset_id IS ?", (dataset_id,))
        con.executemany("INSERT INTO budgets VALUES (?,?,?,?)",
                        [(dataset_id, r.campaign_name, r.month, float(r.budget)) for r in df.itertuples()])
    return len(df)


def load_budgets(con: sqlite3.Connection, dataset_id: str) -> pd.DataFrame:
    return pd.read_sql("SELECT campaign_name, month, budget FROM budgets WHERE dataset_id = ? OR dataset_id IS NULL",
                       con, params=(dataset_id,))


def get_setting(con: sqlite3.Connection, key: str) -> str | None:
    r = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return r[0] if r else None


def set_setting(con: sqlite3.Connection, key: str, value: str | None) -> None:
    with con:
        if value is None:
            con.execute("DELETE FROM settings WHERE key = ?", (key,))
        else:
            con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))
