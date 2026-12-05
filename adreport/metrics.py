"""광고 성과 지표 계산과 기간 처리.

원칙: 필요한 원본 컬럼이 없거나 분모가 0이면 지표는 None(NaN). 임의로 채우지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import config

SUM_COLS = ["impressions", "clicks", "ad_spend", "conversions", "revenue", "budget"]


def metric_available(metric: str, avail: set[str]) -> bool:
    num, den, _ = config.METRICS[metric]
    return num in avail and den in avail


def unavailable_metrics(avail: set[str]) -> dict[str, str]:
    out = {}
    for m, (num, den, _) in config.METRICS.items():
        missing = [c for c in (num, den) if c not in avail]
        if missing:
            out[m] = f"{', '.join(config.STANDARD_COLUMNS[c] for c in missing)} 데이터 없음"
    return out


def add_metrics(agg: pd.DataFrame, avail: set[str]) -> pd.DataFrame:
    agg = agg.copy()
    for m, (num, den, mult) in config.METRICS.items():
        if metric_available(m, avail) and num in agg and den in agg:
            d = agg[den].astype(float)
            agg[m] = np.where(d > 0, agg[num].astype(float) / d.where(d > 0) * mult, np.nan)
        else:
            agg[m] = np.nan
    return agg


def aggregate(df: pd.DataFrame, by: list[str] | None, avail: set[str]) -> pd.DataFrame:
    cols = [c for c in SUM_COLS if c in avail and c in df.columns]
    if by:
        g = df.groupby(by, dropna=False)[cols].sum(min_count=1).reset_index()
        g["rows"] = df.groupby(by, dropna=False).size().values
    else:
        g = df[cols].sum(min_count=1).to_frame().T
        g["rows"] = len(df)
    for c in SUM_COLS:
        if c not in g.columns:
            g[c] = np.nan
    return add_metrics(g, avail)


def pct_change(cur, prev) -> float | None:
    if cur is None or prev is None or pd.isna(cur) or pd.isna(prev) or prev == 0:
        return None
    return float((cur - prev) / abs(prev) * 100)


# ---- 기간 ----

@dataclass
class Period:
    freq: str          # "week" | "month"
    start: pd.Timestamp
    end: pd.Timestamp  # 포함
    label: str

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def to_dict(self) -> dict:
        return {"freq": self.freq, "start": self.start.strftime("%Y-%m-%d"),
                "end": self.end.strftime("%Y-%m-%d"), "label": self.label}


def period_of(date: pd.Timestamp, freq: str) -> Period:
    date = pd.Timestamp(date).normalize()
    if freq == "month":
        start = date.replace(day=1)
        end = start + pd.offsets.MonthEnd(0)
        return Period("month", start, end, start.strftime("%Y-%m"))
    if freq == "week":
        start = date - pd.Timedelta(days=date.weekday())
        end = start + pd.Timedelta(days=6)
        iso = start.isocalendar()
        return Period("week", start, end, f"{iso.year}-W{iso.week:02d} ({start:%m/%d}~{end:%m/%d})")
    raise ValueError("freq는 week 또는 month")


def previous(p: Period) -> Period:
    return period_of(p.start - pd.Timedelta(days=1), p.freq)


def parse_period(text: str, freq: str) -> Period:
    """'2025-05', '2025-W21', '2025-05-19'(해당 주/월), 'latest' 지원."""
    t = text.strip()
    if freq == "week" and "-W" in t.upper():
        y, w = t.upper().split("-W")
        return period_of(pd.Timestamp.fromisocalendar(int(y), int(w[:2]), 1), "week")
    if freq == "month" and len(t) == 7:
        return period_of(pd.Timestamp(t + "-01"), "month")
    return period_of(pd.Timestamp(t), freq)


def resolve_period(df: pd.DataFrame, freq: str, period: str | None = None) -> tuple[Period, Period, dict]:
    """분석 대상 기간과 직전 기간. 기준은 '오늘'이 아니라 데이터의 마지막 날짜."""
    dates = df["date"].dropna()
    if dates.empty:
        raise ValueError("날짜 데이터가 없어 기간 분석을 할 수 없습니다.")
    dmin, dmax = dates.min(), dates.max()
    auto = period in (None, "", "latest")
    cur = period_of(dmax, freq) if auto else parse_period(period, freq)
    fallback_note = None
    if auto:
        covered = ((min(dmax, cur.end) - cur.start).days + 1) / cur.days
        p0 = previous(cur)
        if covered < 0.5 and dates.between(p0.start, p0.end).any():
            fallback_note = (f"최신 기간 {cur.label}은 {dmax:%Y-%m-%d}까지만 데이터가 있어(기간의 {covered:.0%}) "
                             f"직전의 완전한 기간 {p0.label}을 기본 분석 기간으로 사용했습니다. "
                             f"{cur.label}을 보려면 --period {cur.label.split(' ')[0]}")
            cur = p0
    prev = previous(cur)
    info = {
        "data_range": [dmin.strftime("%Y-%m-%d"), dmax.strftime("%Y-%m-%d")],
        "current_partial": bool(dmax < cur.end),
        "current_days_with_data": int(dates[(dates >= cur.start) & (dates <= cur.end)].dt.normalize().nunique()),
        "previous_available": bool(dmin <= prev.end and (dates.between(prev.start, prev.end)).any()),
    }
    if fallback_note:
        info["note"] = fallback_note
        info["fallback_from_partial"] = True
    elif info["current_partial"]:
        info["note"] = (f"현재 기간은 {dmax:%Y-%m-%d}까지만 데이터가 있습니다(부분 기간). "
                        "합계 비교 시 기간 길이 차이에 유의하세요. 비율 지표(ROAS, CPA 등)는 비교 가능합니다.")
    return cur, prev, info


def slice_period(df: pd.DataFrame, p: Period) -> pd.DataFrame:
    return df[(df["date"] >= p.start) & (df["date"] <= p.end)]


def add_period_column(df: pd.DataFrame, freq: str) -> pd.DataFrame:
    df = df.copy()
    if freq == "month":
        df["period"] = df["date"].dt.strftime("%Y-%m")
    else:
        start = df["date"] - pd.to_timedelta(df["date"].dt.day_of_week, unit="D")
        df["period"] = start.dt.strftime("%Y-%m-%d")
    return df


def auto_freq(df: pd.DataFrame) -> str:
    d = df["date"].dropna()
    if d.empty:
        return "month"
    return "month" if (d.max() - d.min()).days > 120 else "week"


def to_records(df: pd.DataFrame, round_to: int = 2) -> list[dict]:
    out = df.copy()
    for c in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[c]):
            out[c] = out[c].dt.strftime("%Y-%m-%d")
        elif pd.api.types.is_float_dtype(out[c]):
            out[c] = out[c].round(round_to)
    out = out.astype(object).where(out.notna(), None)
    return out.to_dict(orient="records")


UNIT_LABELS = {"campaign_name": "캠페인", "platform": "채널"}


def choose_unit(df: pd.DataFrame, avail: set[str], cur: "Period | None", prefer: str = "auto") -> tuple[str | None, str]:
    """이상 징후·분류·예산 재배분을 어떤 단위로 할지 정한다.

    캠페인이 기간을 넘어 이어지지 않으면(예: 캠페인명에 분기가 들어간 캠페인 단위 데이터) 캠페인끼리
    기간 비교가 불가능하므로 채널(platform) 단위로 분석한다."""
    has_c, has_p = "campaign_name" in avail, "platform" in avail
    if prefer == "campaign":
        return ("campaign_name", "사용자 지정") if has_c else (("platform", "캠페인명 없음") if has_p else (None, "단위 없음"))
    if prefer == "platform":
        return ("platform", "사용자 지정") if has_p else (("campaign_name", "채널 정보 없음") if has_c else (None, "단위 없음"))
    if not has_c:
        return ("platform", "캠페인명이 없어 채널 단위로 분석") if has_p else (None, "캠페인명·채널이 없어 전체 합계만 분석")
    if not has_p or cur is None or "date" not in df:
        return "campaign_name", "기본"
    cur_df = slice_period(df, cur)
    prev = previous(cur)
    prev_names = set(slice_period(df, prev)["campaign_name"].dropna())
    spend = cur_df.groupby("campaign_name")["ad_spend"].sum()
    if spend.sum() <= 0:
        return "campaign_name", "기본"
    continuity = spend[spend.index.isin(prev_names)].sum() / spend.sum()
    if continuity < 0.5:
        return "platform", (f"이번 기간 광고비의 {continuity:.0%}만 직전 기간에도 있던 캠페인이라 캠페인끼리 비교할 수 없어 "
                            "채널 단위로 이상 징후·예산 재배분을 분석")
    return "campaign_name", "기본"
