"""데이터 검증 및 정제. 원본에 없는 값은 만들지 않는다."""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

from . import config

_CURRENCY = re.compile(r"[₩￦$€£¥원,\s%]|KRW|USD|EUR|JPY", re.IGNORECASE)


def parse_number(series: pd.Series) -> pd.Series:
    s = series.astype("string").str.strip()
    neg_paren = s.str.match(r"^\(.*\)$", na=False)          # (1,234) 회계식 음수
    s = s.str.replace(r"^\((.*)\)$", r"\1", regex=True)
    s = s.str.replace(_CURRENCY, "", regex=True)
    # 1.234,56 (유럽식) -> 1234.56 : 콤마는 위에서 제거되므로 점이 여러 개인 경우만 처리
    s = s.where(~s.str.count(r"\.").gt(1).fillna(False), s.str.replace(".", "", regex=False))
    out = pd.to_numeric(s, errors="coerce")
    out[neg_paren] = -out[neg_paren]
    return out.astype("float64")


def parse_date(series: pd.Series) -> pd.Series:
    s = series.astype("string").str.strip()
    # 한국식: 2024년 6월 1일, 2024. 6. 1.
    s = s.str.replace(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일?", r"\1-\2-\3", regex=True)
    s = s.str.replace(r"^(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?$", r"\1-\2-\3", regex=True)
    # 기간 표기 '2024-06-01 - 2024-06-07' 은 시작일 사용
    s = s.str.replace(r"^(\d{4}-\d{1,2}-\d{1,2})\s*[-~]\s*\d{4}-\d{1,2}-\d{1,2}$", r"\1", regex=True)
    out = pd.to_datetime(s, errors="coerce", format="mixed")
    # 'A/B/YYYY' 형식은 값마다 따로 추측하면 08/04는 월/일, 28/04는 일/월로 섞인다.
    # 컬럼 전체를 보고 순서를 한 번만 정해 다시 읽는다.
    order = infer_day_order(s)
    if order:
        m = s.str.extract(SLASH_DATE)
        mask = m[0].notna()
        day, mon = (m[0], m[1]) if order == "dmy" else (m[1], m[0])
        year = m[2].where(m[2].str.len() == 4, "20" + m[2])
        out.loc[mask] = pd.to_datetime(year[mask] + "-" + mon[mask] + "-" + day[mask], errors="coerce", format="%Y-%m-%d")
    return out.dt.normalize()


SLASH_DATE = r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4}|\d{2})$"


def infer_day_order(series: pd.Series) -> str | None:
    """'A/B/YYYY' 날짜의 순서: 'dmy'(일/월), 'mdy'(월/일), 판단 불가면 기본 'mdy', 해당 형식이 없으면 None."""
    m = series.astype("string").str.strip().str.extract(SLASH_DATE).dropna()
    if m.empty:
        return None
    a, b = m[0].astype(int), m[1].astype(int)
    if (a > 12).any() and not (b > 12).any():
        return "dmy"
    return "mdy"


def day_order_note(series: pd.Series) -> str | None:
    m = series.astype("string").str.strip().str.extract(SLASH_DATE).dropna()
    if m.empty:
        return None
    a, b = m[0].astype(int), m[1].astype(int)
    if (a > 12).any() and (b > 12).any():
        return "date: 일/월과 월/일 순서가 섞여 있습니다 -> 월/일로 읽었으니 원본을 확인하세요"
    if not (a > 12).any() and not (b > 12).any():
        return "date: 'A/B/YYYY' 형식인데 일/월 순서를 판단할 수 없어 월/일로 읽었습니다 -> 다르면 알려 주세요"
    return f"date: 'A/B/YYYY' 형식을 {'일/월/연도' if infer_day_order(series) == 'dmy' else '월/일/연도'} 순서로 읽었습니다"


DIM_PREFIX = "dim:"


def clean(df: pd.DataFrame, mapping: dict[str, str | None], platform_default: str | None = None,
          dimensions: list[str] | None = None) -> tuple[pd.DataFrame, dict]:
    """원본 DataFrame + 매핑 -> (표준 DataFrame, 검증 리포트)."""
    rep: dict = {"input_rows": int(len(df)), "issues": [], "warnings": [], "dropped": {}, "columns": {}}
    sel = {src: std for src, std in mapping.items() if std}
    out = df[list(sel)].rename(columns=sel).copy()
    dims = [d for d in (dimensions or []) if d in df.columns and not sel.get(d)]
    for d in dims:   # 분석 구분 컬럼(국가·목표 등)은 텍스트로 정리해 함께 보관
        v = df[d].astype("string").str.strip()
        out[DIM_PREFIX + d] = v.where(v != "", pd.NA)
    rep["dimensions"] = dims

    missing_req = [c for c in config.REQUIRED_COLUMNS if c not in out.columns]
    if missing_req:
        rep["issues"].append(f"필수 컬럼 누락: {missing_req} -> 매핑을 직접 지정해야 합니다.")
        rep["ok"] = False
        return out, rep

    # 숫자
    for c in config.NUMERIC_COLUMNS:
        if c in out.columns:
            raw = out[c]
            parsed = parse_number(raw)
            bad = raw.notna() & parsed.isna()
            if bad.any():
                rep["warnings"].append(f"{c}: 숫자로 읽을 수 없는 값 {int(bad.sum())}개 -> 빈 값으로 처리 (예: {raw[bad].head(3).tolist()})")
            out[c] = parsed
    # 날짜
    if "date" in out.columns:
        raw = out["date"]
        parsed = parse_date(raw)
        bad = raw.notna() & parsed.isna()
        if bad.any():
            rep["warnings"].append(f"date: 날짜로 읽을 수 없는 값 {int(bad.sum())}개 (예: {raw[bad].head(3).tolist()})")
        out["date"] = parsed
        note = day_order_note(raw)
        if note:
            rep["warnings"].append(note)
    # 텍스트
    for c in config.TEXT_COLUMNS:
        if c in out.columns:
            out[c] = out[c].astype("string").str.strip().str.replace(r"\s+", " ", regex=True)
            out.loc[out[c] == "", c] = pd.NA
    if platform_default:
        if "platform" in out.columns:
            n = int(out["platform"].isna().sum())
            out["platform"] = out["platform"].fillna(platform_default)
            if n:
                rep["warnings"].append(f"platform 빈 값 {n}개를 사용자가 지정한 '{platform_default}'로 채움")
        else:
            out["platform"] = platform_default

    # 누락값 현황
    for c in out.columns:
        n_null = int(out[c].isna().sum())
        rep["columns"][c] = {"missing": n_null, "missing_pct": round(n_null / max(len(out), 1) * 100, 1)}
        if n_null and c in ("ad_spend", "date", "campaign_name"):
            rep["warnings"].append(f"{c}: 빈 값 {n_null}개 ({rep['columns'][c]['missing_pct']}%)")

    metric_cols = [c for c in config.NUMERIC_COLUMNS if c in out.columns and c != "budget"]
    # 지표 값이 전부 비어 있는 행 제거
    empty = out[metric_cols].isna().all(axis=1)
    if empty.any():
        rep["dropped"]["empty_metric_rows"] = int(empty.sum())
        out = out[~empty]

    # 음수 값: 정정하지 않고 격리(제외)한 뒤 보고
    neg_mask = pd.Series(False, index=out.index)
    for c in metric_cols + (["budget"] if "budget" in out.columns else []):
        m = out[c] < 0
        if m.any():
            rep["issues"].append(f"{c} 음수 값 {int(m.sum())}개 -> 해당 행을 분석에서 제외")
            neg_mask |= m
    if neg_mask.any():
        rep["dropped"]["negative_value_rows"] = int(neg_mask.sum())
        rep["quarantined_sample"] = _sample(df.loc[out.index[neg_mask]])
        out = out[~neg_mask]

    # 논리적으로 맞지 않는 수치 (경고만, 데이터는 유지)
    if {"clicks", "impressions"} <= set(out.columns):
        m = out["clicks"] > out["impressions"]
        if m.any():
            rep["warnings"].append(f"클릭수가 노출수보다 큰 행 {int(m.sum())}개 (CTR 100% 초과) - 원본 확인 필요")
    if {"conversions", "clicks"} <= set(out.columns):
        m = out["conversions"] > out["clicks"]
        if m.any():
            rep["warnings"].append(f"전환수가 클릭수보다 큰 행 {int(m.sum())}개 (뷰스루 전환 포함 가능성) - CVR 100% 초과")
    if {"revenue", "conversions"} <= set(out.columns):
        m = (out["revenue"] > 0) & (out["conversions"] == 0)
        if m.any():
            rep["warnings"].append(f"전환 0인데 매출이 있는 행 {int(m.sum())}개")
    if "ad_spend" in out.columns:
        sp = out["ad_spend"].dropna()
        if len(sp) >= 20:
            q1, q3 = sp.quantile([0.25, 0.75])
            hi = q3 + 3 * (q3 - q1)
            n_out = int((sp > hi).sum()) if hi > 0 else 0
            if n_out:
                rep["warnings"].append(f"광고비 극단값(IQR×3 초과) {n_out}개 - 입력 오류인지 확인 권장 (기준 {hi:,.0f})")

    # 중복
    dup = out.duplicated(keep="first")
    if dup.any():
        rep["dropped"]["exact_duplicates"] = int(dup.sum())
        out = out[~dup]
    key = [c for c in ("date", "campaign_name", "platform", "ad_group", "ad_name") if c in out.columns]
    if key:
        kd = out.duplicated(subset=key, keep=False)
        if kd.any():
            rep["warnings"].append(
                f"같은 {'+'.join(key)} 조합의 행 {int(kd.sum())}개 (값은 다름) - 광고 단위 데이터면 정상, "
                "아니면 중복 업로드 가능성")

    out = out.reset_index(drop=True)
    rep["output_rows"] = int(len(out))
    rep["available_columns"] = [c for c in config.STANDARD_COLUMNS if c in out.columns]
    if "date" in out.columns and out["date"].notna().any():
        rep["date_min"] = out["date"].min().strftime("%Y-%m-%d")
        rep["date_max"] = out["date"].max().strftime("%Y-%m-%d")
    rep["ok"] = True
    return out, rep


def _sample(df: pd.DataFrame, n: int = 5) -> list[dict]:
    return df.head(n).replace({np.nan: None}).to_dict(orient="records")
