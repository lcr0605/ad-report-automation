"""광고 예산 재배분 제안과 예상 성과 시뮬레이션.

가정: 캠페인의 과거 평균 효율(매출/광고비 또는 전환/광고비)이 예산 변경 후에도 유지된다(선형 가정).
보수적 시나리오는 증액분의 효율을 70%로 낮춰 수확 체감을 반영한다.
과거 데이터에 기반한 추정이며 실제 광고 효과를 보장하지 않는다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .metrics import aggregate, metric_available, pct_change

DISCLAIMER = ("이 시뮬레이션은 과거 데이터의 캠페인별 평균 효율이 유지된다는 가정에 기반한 추정치이며, "
              "실제 광고 성과(경쟁, 시즌성, 학습 기간, 수확 체감 등)를 보장하지 않습니다.")
CONSERVATIVE_INCREMENT_EFFICIENCY = 0.7


def _water_fill(amount: float, weights: pd.Series, caps: pd.Series) -> pd.Series:
    """amount를 weights 비율로 나누되 각 항목의 caps를 넘지 않게 배분. 남는 금액은 반환하지 않고 최대한 채움."""
    alloc = pd.Series(0.0, index=weights.index)
    remaining = amount
    active = weights[weights > 0].index.tolist()
    for _ in range(len(weights) + 1):
        if remaining <= 1e-9 or not active:
            break
        w = weights[active] / weights[active].sum()
        give = w * remaining
        room = caps[active] - alloc[active]
        take = np.minimum(give, room)
        alloc[active] += take
        remaining -= take.sum()
        active = [i for i in active if caps[i] - alloc[i] > 1e-9]
    return alloc


def simulate(df: pd.DataFrame, avail: set[str], *, change_pct: float = 0.0, shift_pct: float = 20.0,
             max_cut_pct: float = 50.0, max_increase_pct: float = 30.0, scope_label: str = "",
             unit: str = "campaign_name") -> dict:
    """change_pct: 총예산 증감률(-20 = 20% 축소, 0 = 총액 유지 재배분).
    shift_pct: 총액 유지 재배분 시 저효율 -> 고효율로 옮길 비중(총 광고비 대비 %)."""
    if unit not in avail or "ad_spend" not in avail:
        return {"ok": False, "reason": "캠페인명(또는 채널)과 광고비가 있어야 예산 최적화를 할 수 있습니다."}
    if metric_available("roas", avail):
        basis, out_col = "roas", "revenue"
    elif "conversions" in avail:
        basis, out_col = "conversions_per_spend", "conversions"
    else:
        return {"ok": False, "reason": "매출 또는 전환 데이터가 없어 캠페인 효율을 비교할 수 없습니다."}

    d = df.copy()
    d[unit] = d[unit].fillna("(없음)")
    a = aggregate(d, [unit], avail).set_index(unit)
    a = a[a["ad_spend"] > 0]
    if len(a) < 2:
        return {"ok": False, "reason": "광고비가 있는 캠페인(채널)이 2개 이상이어야 재배분을 제안할 수 있습니다."}

    spend = a["ad_spend"].astype(float)
    outv = a[out_col].fillna(0).astype(float)
    eff = outv / spend
    total = spend.sum()
    avg_eff = outv.sum() / total
    target_total = total * (1 + change_pct / 100)
    new = spend.copy()

    below = eff[eff < avg_eff].sort_values()
    above = eff[eff >= avg_eff]
    max_cut = spend * max_cut_pct / 100
    max_inc = spend * max_increase_pct / 100

    if change_pct < 0:
        # 효율이 낮은 캠페인부터 순서대로 축소
        need = total - target_total
        for cap_pct in (max_cut_pct, 100.0):
            for name in eff.sort_values().index:
                if need <= 1e-9:
                    break
                room = spend[name] * cap_pct / 100 - (spend[name] - new[name])
                take = min(room, need)
                if take > 0:
                    new[name] -= take
                    need -= take
        unmet = max(need, 0.0)
    else:
        # 저효율 -> 고효율로 이동할 금액 (총액 유지 재배분)
        pool_target = total * shift_pct / 100 if change_pct == 0 else 0.0
        inc_total = target_total - total
        # 받을 수 있는 최대 금액
        recv_weights = ((eff[above.index] - avg_eff).clip(lower=0) + 1e-12) * spend[above.index]
        recv_caps = max_inc[above.index]
        capacity = recv_caps.sum()
        pool = min(pool_target, max(capacity - inc_total, 0))
        cut_alloc = pd.Series(0.0, index=spend.index)
        remaining = pool
        for name in below.index:
            if remaining <= 1e-9:
                break
            take = min(max_cut[name], remaining)
            cut_alloc[name] = take
            remaining -= take
        pool = pool - remaining
        new -= cut_alloc
        give = _water_fill(pool + inc_total, recv_weights, recv_caps)
        new[give.index] += give
        leftover = pool + inc_total - give.sum()
        if leftover > 1e-6:
            # 고효율 캠페인 상한이 모두 찬 경우 남은 증액분은 기존 비중대로 배분
            new += leftover * spend / total
        unmet = 0.0

    res = pd.DataFrame({"current_spend": spend, "proposed_spend": new, "efficiency": eff})
    res["change"] = res["proposed_spend"] - res["current_spend"]
    res["change_pct"] = res["change"] / res["current_spend"] * 100
    res["action"] = np.where(res["change_pct"] > 0.5, "확대", np.where(res["change_pct"] < -0.5, "축소", "유지"))
    res[f"current_{out_col}"] = outv
    res[f"expected_{out_col}_linear"] = res["proposed_spend"] * eff
    inc = res["change"].clip(lower=0)
    res[f"expected_{out_col}_conservative"] = (res["current_spend"] + res["change"].clip(upper=0)) * eff \
        + inc * eff * CONSERVATIVE_INCREMENT_EFFICIENCY
    if basis == "roas":
        res["roas_pct"] = eff * 100
    res = res.sort_values("efficiency", ascending=False)

    def totals(spend_col, out_series):
        s, o = res[spend_col].sum(), out_series.sum()
        t = {"ad_spend": round(s, 2), out_col: round(o, 2)}
        if basis == "roas":
            t["roas_pct"] = round(o / s * 100, 1) if s else None
            if "conversions" in avail:
                conv_per_spend = (a["conversions"].fillna(0) / spend).reindex(res.index)
                t["conversions_est"] = round(float((res[spend_col] * conv_per_spend).sum()), 1)
        else:
            t["cpa"] = round(s / o, 2) if o else None
        return t

    before = totals("current_spend", res[f"current_{out_col}"])
    after_lin = totals("proposed_spend", res[f"expected_{out_col}_linear"])
    after_con = totals("proposed_spend", res[f"expected_{out_col}_conservative"])
    if basis == "roas" and "conversions" in avail:
        before["conversions_est"] = round(float(a["conversions"].fillna(0).sum()), 1)

    rows = []
    for name, r in res.iterrows():
        row = {"campaign": name, "action": r.action, "current_spend": round(r.current_spend, 2),
               "proposed_spend": round(r.proposed_spend, 2), "change": round(r.change, 2),
               "change_pct": round(r.change_pct, 1),
               f"current_{out_col}": round(r[f"current_{out_col}"], 2),
               f"expected_{out_col}_linear": round(r[f"expected_{out_col}_linear"], 2),
               f"expected_{out_col}_conservative": round(r[f"expected_{out_col}_conservative"], 2)}
        if basis == "roas":
            row["roas_pct"] = round(r.roas_pct, 1)
        else:
            row["cpa"] = round(1 / r.efficiency, 2) if r.efficiency else None
        rows.append(row)

    mode = "총액 유지 재배분" if change_pct == 0 else (f"총예산 {abs(change_pct):g}% 축소" if change_pct < 0 else f"총예산 {change_pct:g}% 증액")
    return {
        "ok": True, "mode": mode, "scope": scope_label, "basis": basis, "unit": unit,
        "unit_label": {"campaign_name": "캠페인", "platform": "채널"}.get(unit, unit),
        "params": {"change_pct": change_pct, "shift_pct": shift_pct if change_pct == 0 else None,
                   "max_cut_pct": max_cut_pct, "max_increase_pct": max_increase_pct,
                   "conservative_efficiency_pct": round(CONSERVATIVE_INCREMENT_EFFICIENCY * 100)},
        "average_efficiency": {"roas_pct": round(avg_eff * 100, 1)} if basis == "roas" else {"cpa": round(1 / avg_eff, 2) if avg_eff else None},
        "campaigns": rows,
        "totals": {"before": before, "after_linear": after_lin, "after_conservative": after_con,
                   f"{out_col}_change_pct_linear": _r(pct_change(after_lin[out_col], before[out_col])),
                   f"{out_col}_change_pct_conservative": _r(pct_change(after_con[out_col], before[out_col]))},
        "unmet_cut": round(unmet, 2) if unmet else 0,
        "assumptions": [
            "캠페인별 과거 평균 효율(매출÷광고비)이 예산 변경 후에도 유지된다고 가정 (선형)",
            f"보수적 시나리오: 증액분 효율을 {int(CONSERVATIVE_INCREMENT_EFFICIENCY * 100)}%로 낮춰 수확 체감 반영",
            f"{ {'campaign_name': '캠페인', 'platform': '채널'}.get(unit, unit) }당 축소 상한 {max_cut_pct:g}%, "
            f"증액 상한 {max_increase_pct:g}% (급격한 변경은 학습 기간 재진입 위험)",
        ],
        "disclaimer": DISCLAIMER,
    }


def _r(x):
    return None if x is None else round(x, 1)
