"""이상 징후 탐지: ROAS 급락, CPA 급증, 예산 초과, 성과 저하 원인 분해."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import config
from .metrics import Period, add_period_column, aggregate, metric_available, pct_change, previous, slice_period


def _f(x) -> float | None:
    return None if x is None or pd.isna(x) else round(float(x), 2)


def decompose_roas(cur: pd.Series, prev: pd.Series) -> dict | None:
    """ROAS = 객단가(매출/전환) × CVR(전환/클릭) ÷ CPC(광고비/클릭).
    로그 분해로 ROAS 변화에 각 요인이 기여한 비중을 계산한다."""
    need = ["revenue", "conversions", "clicks", "ad_spend"]
    if any(pd.isna(cur.get(c)) or pd.isna(prev.get(c)) or cur.get(c) <= 0 or prev.get(c) <= 0 for c in need):
        return None
    aov = (cur.revenue / cur.conversions, prev.revenue / prev.conversions)
    cvr = (cur.conversions / cur.clicks, prev.conversions / prev.clicks)
    cpc = (cur.ad_spend / cur.clicks, prev.ad_spend / prev.clicks)
    logs = {"객단가": math.log(aov[0] / aov[1]), "CVR": math.log(cvr[0] / cvr[1]), "CPC": -math.log(cpc[0] / cpc[1])}
    total = sum(logs.values())
    factors = {
        "객단가(매출/전환)": pct_change(*aov),
        "CVR": pct_change(*cvr),
        "CPC": pct_change(*cpc),
    }
    if "impressions" in cur and not pd.isna(cur.get("impressions")) and not pd.isna(prev.get("impressions")) \
            and cur.impressions > 0 and prev.impressions > 0:
        factors["CTR"] = pct_change(cur.clicks / cur.impressions, prev.clicks / prev.impressions)
    main = min(logs, key=logs.get) if total < 0 else max(logs, key=logs.get)
    return {
        "factor_change_pct": {k: (round(v, 1) if v is not None else None) for k, v in factors.items()},
        "contribution_share_pct": {k: round(v / total * 100, 1) for k, v in logs.items()} if abs(total) > 1e-9 else {},
        "main_driver": main,
        "explanation": _explain(main, factors, total < 0),
    }


def _explain(main: str, factors: dict, is_drop: bool) -> str:
    if not is_drop:
        return f"ROAS 개선의 주 요인은 {main} 변화입니다."
    hints = {
        "CPC": "클릭당 비용 상승 -> 입찰 경쟁 심화, 타깃 축소, 품질 점수 하락 가능성",
        "CVR": "전환율 하락 -> 랜딩 페이지, 오퍼, 타깃 적합도, 트래킹 오류 점검 필요",
        "객단가": "전환당 매출 하락 -> 저가 상품 비중 증가, 할인, 장바구니 규모 축소 가능성",
    }
    msg = f"ROAS 하락의 주 요인: {main}. {hints[main]}"
    ctr = factors.get("CTR")
    if ctr is not None and ctr <= -15:
        msg += f" / CTR도 {ctr:.0f}% 하락 -> 광고 소재 피로도 가능성"
    return msg


def decompose_cpa(cur: pd.Series, prev: pd.Series) -> dict | None:
    """CPA = CPC ÷ CVR."""
    need = ["conversions", "clicks", "ad_spend"]
    if any(pd.isna(cur.get(c)) or pd.isna(prev.get(c)) or cur.get(c) <= 0 or prev.get(c) <= 0 for c in need):
        return None
    cpc = pct_change(cur.ad_spend / cur.clicks, prev.ad_spend / prev.clicks)
    cvr = pct_change(cur.conversions / cur.clicks, prev.conversions / prev.clicks)
    main = "CPC 상승" if math.log(1 + (cpc or 0) / 100) >= -math.log(1 + (cvr or 0) / 100) else "CVR 하락"
    return {"factor_change_pct": {"CPC": _r(cpc), "CVR": _r(cvr)}, "main_driver": main}


def _r(x):
    return None if x is None else round(x, 1)


def detect(df: pd.DataFrame, avail: set[str], freq: str, cur: Period, budgets: pd.DataFrame | None = None,
           thresholds: dict | None = None, unit: str | None = "campaign_name") -> dict:
    """unit: 기간 비교 단위 ('campaign_name' | 'platform' | None=전체). 예산 초과는 항상 캠페인 단위."""
    th = {**config.ANOMALY_DEFAULTS, **(thresholds or {})}
    out: dict = {"thresholds": th, "items": [], "skipped": [], "unit": unit}
    if "date" not in avail:
        out["skipped"].append("날짜가 없어 기간 대비 이상 징후 탐지를 할 수 없습니다.")
        return out
    key = unit if unit in avail else None
    if key is None:
        out["skipped"].append("캠페인명·채널이 없어 전체 합계 기준으로만 탐지합니다.")

    d = df.copy()
    for c in ("campaign_name", "platform"):
        if c in d:
            d[c] = d[c].fillna(f"({config.STANDARD_COLUMNS[c]} 없음)")
    prev = previous(cur)
    base_periods = []
    p = prev
    for _ in range(int(th["baseline_periods"])):
        base_periods.append(p)
        p = previous(p)

    cur_df, prev_df = slice_period(d, cur), slice_period(d, prev)
    base_df = d[(d["date"] >= base_periods[-1].start) & (d["date"] <= base_periods[0].end)]
    if prev_df.empty:
        out["skipped"].append(f"직전 기간({prev.label}) 데이터가 없어 기간 대비 탐지를 건너뜁니다.")
    by = [key] if key else None
    a_cur = aggregate(cur_df, by, avail).set_index(key) if key else aggregate(cur_df, None, avail).assign(k="전체").set_index("k")
    a_prev = aggregate(prev_df, by, avail).set_index(key) if key else aggregate(prev_df, None, avail).assign(k="전체").set_index("k")
    a_base = aggregate(base_df, by, avail).set_index(key) if key else aggregate(base_df, None, avail).assign(k="전체").set_index("k")
    total_spend = cur_df["ad_spend"].sum() if "ad_spend" in cur_df else 0

    for name, row in a_cur.iterrows():
        spend = row.get("ad_spend")
        if total_spend and (pd.isna(spend) or spend / total_spend < th["min_spend_share"]):
            continue
        if name not in a_prev.index:
            continue
        pr = a_prev.loc[name]
        bs = a_base.loc[name] if name in a_base.index else None

        if metric_available("roas", avail):
            ch = pct_change(row.roas, pr.roas)
            ch_b = pct_change(row.roas, bs.roas) if bs is not None else None
            hit_p = ch is not None and ch <= -th["roas_drop_pct"]
            hit_b = ch_b is not None and ch_b <= -th["roas_drop_pct"]
            if hit_p or hit_b:
                out["items"].append({
                    "type": "roas_drop", "label": "ROAS 급락" if hit_p else "ROAS 지속 하락", "campaign": name,
                    "severity": "high" if (hit_p and hit_b) else "medium",
                    "trigger": "직전 기간 대비" if hit_p and not hit_b else ("기준선(직전 평균) 대비" if hit_b and not hit_p else "직전·기준선 모두"),
                    "current": _f(row.roas), "previous": _f(pr.roas), "baseline": _f(bs.roas) if bs is not None else None,
                    "change_pct": round(ch, 1), "change_vs_baseline_pct": _r(ch_b),
                    "spend_current": _f(spend), "diagnosis": decompose_roas(row, pr if hit_p else bs),
                })
        if metric_available("cpa", avail):
            ch = pct_change(row.cpa, pr.cpa)
            ch_b = pct_change(row.cpa, bs.cpa) if bs is not None else None
            hit_p = ch is not None and ch >= th["cpa_spike_pct"]
            hit_b = ch_b is not None and ch_b >= th["cpa_spike_pct"]
            if hit_p or hit_b:
                out["items"].append({
                    "type": "cpa_spike", "label": "CPA 급증" if hit_p else "CPA 지속 상승", "campaign": name,
                    "severity": "high" if (hit_p and hit_b) else "medium",
                    "trigger": "직전 기간 대비" if hit_p and not hit_b else ("기준선(직전 평균) 대비" if hit_b and not hit_p else "직전·기준선 모두"),
                    "current": _f(row.cpa), "previous": _f(pr.cpa), "baseline": _f(bs.cpa) if bs is not None else None,
                    "change_pct": round(ch, 1), "change_vs_baseline_pct": _r(ch_b),
                    "spend_current": _f(spend), "diagnosis": decompose_cpa(row, pr if hit_p else bs),
                })

    out["items"].extend(_budget_overruns(d, avail, cur, budgets,
                                         "campaign_name" if "campaign_name" in avail else None, out["skipped"]))
    sev = {"high": 0, "medium": 1, "low": 2}
    out["items"].sort(key=lambda x: (sev.get(x["severity"], 3), -(x.get("spend_current") or 0)))
    return out


def _budget_overruns(d: pd.DataFrame, avail: set[str], cur: Period, budgets: pd.DataFrame | None,
                     key: str | None, skipped: list[str]) -> list[dict]:
    items: list[dict] = []
    cur_df = slice_period(d, cur)
    if "budget" in avail and key:
        sub = cur_df.dropna(subset=["budget", "ad_spend"])
        g = sub.groupby(key)[["ad_spend", "budget"]].sum()
        for name, r in g.iterrows():
            if r.budget > 0 and r.ad_spend > r.budget:
                items.append(_overrun(name, r.ad_spend, r.budget, f"{cur.label} (CSV budget 컬럼 합계 기준)"))
        return items
    if budgets is not None and not budgets.empty and key:
        monthly = budgets[budgets["month"].notna()]
        whole = budgets[budgets["month"].isna()]
        if not monthly.empty:
            m = add_period_column(d, "month").groupby(["period", key])["ad_spend"].sum().reset_index()
            m = m.merge(monthly, left_on=["period", key], right_on=["month", "campaign_name"] if key != "campaign_name" else ["month", key])
            for r in m.itertuples():
                if r.ad_spend > r.budget:
                    items.append(_overrun(getattr(r, key), r.ad_spend, r.budget, f"{r.period} 월 예산 기준"))
        if not whole.empty:
            t = d.groupby(key)["ad_spend"].sum()
            for r in whole.itertuples():
                if r.campaign_name in t and t[r.campaign_name] > r.budget:
                    items.append(_overrun(r.campaign_name, t[r.campaign_name], r.budget, "전체 기간 예산 기준"))
        return items
    skipped.append("예산 데이터(budget 컬럼 또는 budgets.csv)가 없어 예산 초과 탐지를 건너뜁니다.")
    return items


def _overrun(name, spend, budget, basis) -> dict:
    pct = (spend - budget) / budget * 100
    return {"type": "budget_overrun", "label": "예산 초과", "campaign": name,
            "severity": "high" if pct >= 20 else "medium", "spend_current": float(spend),
            "budget": float(budget), "overrun_pct": round(pct, 1), "basis": basis}


def classify(campaigns: pd.DataFrame, prev: pd.DataFrame | None, avail: set[str], overall: pd.Series,
             key: str = "campaign_name") -> list[dict]:
    """캠페인(또는 채널)을 고성과 / 평균 / 저성과 / 악화 중으로 분류."""
    use = "roas" if metric_available("roas", avail) else ("cpa" if metric_available("cpa", avail) else None)
    if use is None or campaigns.empty:
        return []
    ref = overall[use]
    res = []
    for _, r in campaigns.iterrows():
        v = r[use]
        if pd.isna(v) or pd.isna(ref) or ref == 0:
            seg = "판단 불가"
        else:
            ratio = v / ref if use == "roas" else ref / v
            seg = "고성과" if ratio >= 1.2 else ("저성과" if ratio < 0.8 else "평균")
        trend = None
        if prev is not None and r[key] in prev.index:
            trend = pct_change(v, prev.loc[r[key], use])
            if trend is not None and ((use == "roas" and trend <= -15) or (use == "cpa" and trend >= 15)) and seg != "저성과":
                seg = seg + " · 악화 중"
        res.append({"campaign": r[key], "segment": seg, "basis": use,
                    "value": _f(v), "vs_overall_pct": _r(pct_change(v, ref)), "trend_pct": _r(trend)})
    return res
