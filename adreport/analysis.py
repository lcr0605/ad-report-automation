"""데이터셋 성과 분석: 전체 KPI, 캠페인/플랫폼별, 기간 추이, 기간 비교, 이상 징후, 분류."""
from __future__ import annotations

import pandas as pd

from . import anomaly, config, scope as scope_mod, store
from .metrics import (UNIT_LABELS, add_period_column, aggregate, auto_freq, choose_unit, pct_change, resolve_period,
                      slice_period,
                      to_records, unavailable_metrics)

KPI_KEYS = ["ad_spend", "revenue", "conversions", "clicks", "impressions", "roas", "cpa", "ctr", "cpc", "cvr"]


def _kpis(agg_row: pd.Series, avail: set[str]) -> dict:
    out = {}
    for k in KPI_KEYS:
        if k in config.METRICS:
            num, den, _ = config.METRICS[k]
            if num not in avail or den not in avail:
                out[k] = None
                continue
        elif k not in avail:
            out[k] = None
            continue
        v = agg_row.get(k)
        out[k] = None if v is None or pd.isna(v) else round(float(v), 2)
    return out


def _delta(cur: dict, prev: dict) -> dict:
    return {k: (round(pct_change(cur[k], prev.get(k)), 1) if pct_change(cur[k], prev.get(k)) is not None else None)
            for k in cur}


def _group_table(cur_df, prev_df, col, avail) -> list[dict]:
    a = aggregate(cur_df, [col], avail)
    if prev_df is not None and not prev_df.empty:
        p = aggregate(prev_df, [col], avail).set_index(col)
        for m in ["ad_spend", "revenue", "roas", "cpa", "ctr", "cvr"]:
            a[f"{m}_prev"] = a[col].map(p[m]) if m in p else None
            a[f"{m}_chg_pct"] = [pct_change(c, pv) for c, pv in zip(a[m], a[f"{m}_prev"])]
    total_spend = a["ad_spend"].sum()
    a["spend_share_pct"] = a["ad_spend"] / total_spend * 100 if total_spend else None
    sort_key = "roas" if a["roas"].notna().any() else "ad_spend"
    a = a.sort_values(sort_key, ascending=False, na_position="last")
    return to_records(a.drop(columns=["budget"], errors="ignore"))


def analyze(con, dataset_id: str | None = None, freq: str | None = None, period: str | None = None,
            thresholds: dict | None = None, unit: str = "auto", revenue_scope: str = "auto") -> dict:
    """unit: 'auto' | 'campaign' | 'platform' - 이상 징후·분류·예산 재배분 단위.
    revenue_scope: 'auto' | 'off' - 매출이 구조적으로 없는 그룹을 효율 분석에서 뺄지."""
    ds = store.get_dataset(con, dataset_id)
    did = ds["dataset_id"]
    avail = set(ds["available_columns"])
    df = store.load_frame(con, did)
    for c in ("campaign_name", "platform"):
        if c in avail:
            df[c] = df[c].fillna(f"({config.STANDARD_COLUMNS[c]} 없음)")

    res: dict = {
        "dataset": {k: ds[k] for k in ("dataset_id", "source_file", "row_count", "date_min", "date_max")},
        "available_columns": sorted(avail),
        "unavailable_metrics": unavailable_metrics(avail),
        "notes": [],
    }
    overall = aggregate(df, None, avail).iloc[0]
    res["overall"] = _kpis(overall, avail)

    # 매출 대상 범위: 효율 분석(ROAS·이상 징후·분류·재배분)은 eff 데이터로, 규모 지표는 전체로
    scope = scope_mod.detect_revenue_scope(df, avail) if revenue_scope != "off" else None
    mask = scope_mod.scope_mask(df, scope)
    eff = df[mask]
    res["revenue_scope"] = scope
    if scope:
        res["notes"].append(scope["reason"])
        res["overall"]["roas_scope"] = _kpis(aggregate(eff, None, avail).iloc[0], avail)["roas"]

    has_date = "date" in avail and df["date"].notna().any()
    cur_df, prev_df = df, None
    if has_date:
        freq = freq or auto_freq(df)
        cur, prev, pinfo = resolve_period(df, freq, period)
        cur_df, prev_df = slice_period(df, cur), slice_period(df, prev)
        res["period"] = {"current": cur.to_dict(), "previous": prev.to_dict(), **pinfo}
        if pinfo.get("note"):
            res["notes"].append(pinfo["note"])
        c_kpi = _kpis(aggregate(cur_df, None, avail).iloc[0], avail)
        p_kpi = _kpis(aggregate(prev_df, None, avail).iloc[0], avail) if not prev_df.empty else {k: None for k in c_kpi}
        eff_cur, eff_prev = slice_period(eff, cur), slice_period(eff, prev)
        if scope:
            c_kpi["roas_scope"] = _kpis(aggregate(eff_cur, None, avail).iloc[0], avail)["roas"] if not eff_cur.empty else None
            p_kpi["roas_scope"] = _kpis(aggregate(eff_prev, None, avail).iloc[0], avail)["roas"] if not eff_prev.empty else None
        res["current"] = c_kpi
        res["previous"] = p_kpi
        res["change_pct"] = _delta(c_kpi, p_kpi)
        # 기간 추이 (전체 기간)
        t = aggregate(add_period_column(df, freq), ["period"], avail).sort_values("period")
        res["trend"] = to_records(t[["period", "ad_spend", "revenue", "conversions", "clicks", "impressions",
                                     "roas", "cpa", "ctr", "cpc", "cvr"]])
        if cur_df.empty:
            res["notes"].append(f"선택한 기간({cur.label})에 데이터가 없습니다.")
    else:
        res["notes"].append("날짜가 없어 전체 기간 합계로만 분석합니다 (주간·월간 비교 불가).")
        cur = None
        eff_cur, eff_prev = eff, None

    res["dimensions"] = scope_mod.dimension_tables(df, cur_df, prev_df, avail, scope, mask)

    if "campaign_name" in avail:
        res["by_campaign"] = _group_table(eff_cur, eff_prev, "campaign_name", avail)
        res["by_campaign_all_time"] = _group_table(eff, None, "campaign_name", avail)
    if "platform" in avail:
        res["by_platform"] = _group_table(eff_cur, eff_prev, "platform", avail)

    key, why = choose_unit(eff, avail, cur, unit)
    res["unit"] = {"key": key, "label": UNIT_LABELS.get(key, "전체"), "reason": why}
    if why not in ("기본", "사용자 지정"):
        res["notes"].append(why)

    # 저성과 캠페인(채널)과 분류
    if key and not eff_cur.empty:
        camp = aggregate(eff_cur, [key], avail)
        prev_camp = aggregate(eff_prev, [key], avail).set_index(key) \
            if eff_prev is not None and not eff_prev.empty else None
        ov = aggregate(eff_cur, None, avail).iloc[0]
        res["segments"] = anomaly.classify(camp, prev_camp, avail, ov, key=key)
        res["low_performers"] = [s for s in res["segments"] if s["segment"].startswith("저성과") or "악화" in s["segment"]]

    if has_date and cur is not None:
        budgets = store.load_budgets(con, did)
        res["anomalies"] = anomaly.detect(eff, avail, freq, cur, budgets, thresholds, unit=key)
    return res
