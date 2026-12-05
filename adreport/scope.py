"""데이터의 성질을 보고 분석 범위를 정한다.

1) 매출 대상 범위 (revenue scope)
   도달·영상 조회처럼 원래 매출을 목표로 하지 않는 캠페인이 섞여 있으면, 매출이 0인 광고비가 ROAS를
   끌어내리고 예산 재배분이 "인지도 캠페인 축소"로 잘못 기운다.
   어떤 분석 구분 값(예: 목표=Reach)이 충분히 많은 행에서 매출이 '항상' 0이면 구조적으로 매출이 없는
   그룹으로 보고, ROAS·이상 징후·예산 재배분 같은 효율 분석에서 뺀다. 광고비·노출 같은 규모 지표는
   전체 기준을 유지한다. 판단 근거는 데이터셋 이름이 아니라 값의 분포뿐이다.

2) 구분별 성과표
   리포트에 넣을 분석 구분을 고른다. 매출 대상 판별에 쓰인 구분을 먼저, 그다음 구분 값 사이의 효율 차이가
   큰 순서로 최대 2개.
"""
from __future__ import annotations

import pandas as pd

from .metrics import aggregate, pct_change, to_records

DIM_PREFIX = "dim:"
MIN_ROWS_PER_VALUE = 20        # 우연히 매출이 0인 소수 행을 구조적 0으로 오판하지 않기 위한 최소 행 수
MIN_EXCLUDED_SHARE = 0.05      # 제외할 광고비가 이보다 적으면 범위를 나누지 않는다
MAX_TABLE_VALUES = 15


def dim_columns(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns if str(c).startswith(DIM_PREFIX)]


def detect_revenue_scope(df: pd.DataFrame, avail: set[str]) -> dict | None:
    if "revenue" not in avail or "ad_spend" not in avail or df.empty:
        return None
    total_spend = df["ad_spend"].sum()
    if not total_spend or df["revenue"].sum() <= 0:
        return None
    best = None
    for col in dim_columns(df):
        g = df.groupby(col, dropna=True).agg(spend=("ad_spend", "sum"), rev=("revenue", "sum"),
                                             rows=("ad_spend", "size"), rev_rows=("revenue", lambda s: (s > 0).sum()))
        if len(g) < 2:
            continue
        zero = g[(g["rev_rows"] == 0) & (g["rows"] >= MIN_ROWS_PER_VALUE) & (g["spend"] > 0)]
        keep = g.drop(zero.index)
        if zero.empty or keep.empty or keep["rev"].sum() <= 0:
            continue
        share = zero["spend"].sum() / total_spend
        if share < MIN_EXCLUDED_SHARE:
            continue
        cand = (share, -len(g), col, zero, keep)
        if best is None or cand[:2] > best[:2]:
            best = cand
    if best is None:
        return None
    share, _, col, zero, keep = best
    name = col[len(DIM_PREFIX):]
    excluded = [str(v) for v in zero.sort_values("spend", ascending=False).index]
    included = [str(v) for v in keep.sort_values("spend", ascending=False).index]
    return {
        "dimension": name,
        "included": included,
        "excluded": excluded,
        "excluded_spend_share_pct": round(share * 100, 1),
        "reason": (f"'{name}' 값 중 {', '.join(excluded)}은(는) 전체 기간 동안 매출이 한 번도 없어(광고비의 "
                   f"{share * 100:.1f}%) 매출을 목표로 하지 않는 캠페인으로 보고, ROAS·이상 징후·예산 재배분은 "
                   f"{', '.join(included)}만으로 분석했습니다. 광고비·노출 같은 규모 지표는 전체 기준입니다."),
    }


def scope_mask(df: pd.DataFrame, scope: dict | None) -> pd.Series:
    if not scope:
        return pd.Series(True, index=df.index)
    col = DIM_PREFIX + scope["dimension"]
    if col not in df.columns:
        return pd.Series(True, index=df.index)
    return ~df[col].astype("string").isin(scope["excluded"])


def _dim_table(cur_df, prev_df, col, avail) -> list[dict]:
    a = aggregate(cur_df, [col], avail)
    if prev_df is not None and not prev_df.empty:
        p = aggregate(prev_df, [col], avail).set_index(col)
        for m in ("ad_spend", "roas", "cpa"):
            if m in p:
                a[f"{m}_chg_pct"] = [pct_change(c, p[m].get(k)) for k, c in zip(a[col], a[m])]
    total = a["ad_spend"].sum()
    a["spend_share_pct"] = a["ad_spend"] / total * 100 if total else None
    a = a.sort_values("ad_spend", ascending=False).rename(columns={col: "value"})
    return to_records(a.drop(columns=["budget"], errors="ignore").head(MAX_TABLE_VALUES))


def _spread(df: pd.DataFrame, col: str, avail: set[str], metric: str) -> float:
    """구분 값 사이 효율 차이: 광고비 가중 평균 대비 값별 효율의 가중 표준편차 비율."""
    a = aggregate(df, [col], avail)
    a = a[a["ad_spend"] > 0].dropna(subset=[metric])
    if len(a) < 2:
        return 0.0
    w = a["ad_spend"] / a["ad_spend"].sum()
    mean = (a[metric] * w).sum()
    if not mean:
        return 0.0
    return float(((((a[metric] - mean) ** 2) * w).sum()) ** 0.5 / abs(mean))


def dimension_tables(df: pd.DataFrame, cur_df: pd.DataFrame, prev_df, avail: set[str], scope: dict | None,
                     eff_mask: pd.Series | None = None, limit: int = 2) -> list[dict]:
    """매출 대상 판별 기준 구분은 전체 데이터로(무엇이 빠졌는지 보이도록), 나머지 구분은 매출 대상 데이터로 만든다."""
    cols = [c for c in dim_columns(df) if 2 <= df[c].nunique(dropna=True) <= MAX_TABLE_VALUES]
    if not cols:
        return []
    metric = "roas" if "revenue" in avail else ("cpa" if "conversions" in avail else None)
    eff_df = df[eff_mask] if eff_mask is not None else df
    chosen = []
    if scope and DIM_PREFIX + scope["dimension"] in cols:
        chosen.append(DIM_PREFIX + scope["dimension"])
    if metric:
        ranked = sorted((c for c in cols if c not in chosen), key=lambda c: _spread(eff_df, c, avail, metric), reverse=True)
    else:
        ranked = [c for c in cols if c not in chosen]
    chosen += ranked[: max(0, limit - len(chosen))]
    def _eff(x):
        return x[eff_mask.reindex(x.index, fill_value=True)] if (x is not None and eff_mask is not None) else x

    out = []
    for col in chosen:
        name = col[len(DIM_PREFIX):]
        is_scope_dim = bool(scope and name == scope["dimension"])
        if is_scope_dim or not scope:
            rows = _dim_table(cur_df, prev_df, col, avail)
        else:
            rows = _dim_table(_eff(cur_df), _eff(prev_df), col, avail)
        if is_scope_dim:
            for r in rows:
                r["revenue_target"] = str(r["value"]) not in scope["excluded"]
        out.append({"dimension": name, "rows": rows,
                    "basis": "전체" if (is_scope_dim or not scope) else f"매출 대상 ({scope['dimension']}: {', '.join(scope['included'])})",
                    "why": "매출 대상 판별 기준" if scope and name == scope["dimension"] else
                           (f"값 사이 {'ROAS' if metric == 'roas' else 'CPA'} 차이가 큰 구분" if metric else "분석 구분")})
    return out
