"""실무 주간 리포트 항목: 목표 대비 달성률, 소재별 성과, 다음 기간 액션 플랜.

숫자는 모두 여기서 계산하고, 액션 플랜 문장에도 리포트 JSON에 있는 값만 넣는다.
"""
from __future__ import annotations

import json

import pandas as pd

from . import store
from .metrics import aggregate, pct_change, to_records

TARGET_METRICS = {"roas": "ROAS", "cpa": "CPA"}
STATUS_NEAR = 90.0            # 달성률 90% 이상 100% 미만이면 '근접'
CREATIVE_MIN_IMPRESSIONS = 1000
CREATIVE_MIN_SPEND_SHARE = 1.0  # 노출 데이터가 없을 때: 광고비 비중 1% 이상만 순위에 넣음
CREATIVE_TOP_N = 3
CREATIVE_TABLE_ROWS = 10
FATIGUE_CTR_DROP_PCT = 30.0   # 직전 기간 대비 CTR 30% 이상 하락하면 소재 피로 의심
ACTION_MAX = 7


# ── 목표 ────────────────────────────────────────────────────────
def _target_key(dataset_id: str | None) -> str:
    return f"targets:{dataset_id}" if dataset_id else "targets"


def load_targets(con, dataset_id: str | None) -> dict:
    """데이터셋 전용 목표가 있으면 그것을, 없으면 공통 목표를 쓴다."""
    for key in (_target_key(dataset_id), _target_key(None)):
        raw = store.get_setting(con, key)
        if raw:
            t = json.loads(raw)
            t["scope"] = "데이터셋 전용" if key != "targets" else "공통"
            return t
    return {}


def save_targets(con, dataset_id: str | None, *, roas: float | None = None, cpa: float | None = None,
                 name: str | None = None, clear: bool = False) -> dict:
    key = _target_key(dataset_id)
    if clear:
        store.set_setting(con, key, None)
        return {}
    raw = store.get_setting(con, key)
    t = json.loads(raw) if raw else {"overall": {}, "units": {}}
    slot = t["units"].setdefault(name, {}) if name else t["overall"]
    if roas is not None:
        slot["roas"] = float(roas)
    if cpa is not None:
        slot["cpa"] = float(cpa)
    store.set_setting(con, key, json.dumps(t, ensure_ascii=False))
    return t


def _achievement(metric: str, target: float, actual: float | None) -> dict:
    if actual is None or not target:
        return {"achievement_pct": None, "status": "계산 불가"}
    if metric == "cpa":                     # 낮을수록 좋은 지표: 목표 ÷ 실제
        pct = target / actual * 100 if actual else None
    else:
        pct = actual / target * 100
    if pct is None:
        return {"achievement_pct": None, "status": "계산 불가"}
    pct = round(pct, 1)
    status = "달성" if pct >= 100 else ("근접" if pct >= STATUS_NEAR else "미달")
    return {"achievement_pct": pct, "status": status}


def achievements(targets: dict, overall_actual: dict, rows_by_name: dict[str, dict], basis_note: str | None) -> dict:
    """targets: {"overall": {"roas": 300, "cpa": 20}, "units": {"Meta": {"roas": 250}}}"""
    if not targets or not (targets.get("overall") or targets.get("units")):
        return {"set": False, "reason": "목표가 등록되지 않았습니다. `ad-report targets --roas 300 --cpa 20`으로 등록하세요.",
                "rows": []}
    rows = []
    for metric, target in (targets.get("overall") or {}).items():
        if metric not in TARGET_METRICS:
            continue
        actual = overall_actual.get(metric)
        rows.append({"name": "전체", "metric": metric, "metric_label": TARGET_METRICS[metric], "target": target,
                     "actual": actual, **_achievement(metric, target, actual)})
    for name, ts in (targets.get("units") or {}).items():
        r = rows_by_name.get(name)
        for metric, target in ts.items():
            if metric not in TARGET_METRICS:
                continue
            actual = r.get(metric) if r else None
            rows.append({"name": name, "metric": metric, "metric_label": TARGET_METRICS[metric], "target": target,
                         "actual": actual, **_achievement(metric, target, actual),
                         **({} if r else {"status": "데이터 없음"})})
    return {"set": True, "scope": targets.get("scope"), "basis": basis_note, "rows": rows,
            "missed": [r for r in rows if r["status"] == "미달"]}


# ── 소재별 성과 ──────────────────────────────────────────────────
def _main_value(df: pd.DataFrame, col: str) -> pd.Series:
    """소재별로 광고비가 가장 많은 캠페인·매체 (맥락 표시용)."""
    g = df.groupby(["ad_name", col], dropna=True)["ad_spend"].sum().reset_index()
    g = g.sort_values("ad_spend", ascending=False).drop_duplicates("ad_name")
    return g.set_index("ad_name")[col]


def creatives(cur_all: pd.DataFrame, prev_all: pd.DataFrame | None, cur_eff: pd.DataFrame,
              avail: set[str]) -> dict:
    """cur_all: 이번 기간 전체 (CTR·CPC 기준), cur_eff: 매출 대상 범위 (ROAS·CPA 기준)."""
    if "ad_name" not in avail:
        return {"available": False, "reason": "소재(광고 이름) 컬럼이 없어 소재별 분석을 건너뜁니다."}
    cur_all = cur_all[cur_all["ad_name"].notna()]
    if cur_all.empty:
        return {"available": False, "reason": "이번 기간에 소재 데이터가 없습니다."}

    a = aggregate(cur_all, ["ad_name"], avail)
    total = a["ad_spend"].sum()
    a["spend_share_pct"] = a["ad_spend"] / total * 100 if total else None
    for col in ("platform", "campaign_name"):
        if col in avail:
            a[f"main_{col}"] = a["ad_name"].map(_main_value(cur_all, col))
    if "impressions" in avail and a["impressions"].notna().any():
        eligible = a["impressions"] >= CREATIVE_MIN_IMPRESSIONS
        rule = f"노출 {CREATIVE_MIN_IMPRESSIONS:,}회 이상 소재만 순위에 포함"
    else:
        eligible = a["spend_share_pct"] >= CREATIVE_MIN_SPEND_SHARE
        rule = f"광고비 비중 {CREATIVE_MIN_SPEND_SHARE:g}% 이상 소재만 순위에 포함"
    a["eligible"] = eligible

    # ROAS·CPA는 매출 대상 범위 기준으로 다시 계산
    eff = cur_eff[cur_eff["ad_name"].notna()]
    if not eff.empty and ({"revenue", "conversions"} & avail):
        e = aggregate(eff, ["ad_name"], avail).set_index("ad_name")
        for m in ("roas", "cpa", "cvr"):
            if m in e:
                a[m] = a["ad_name"].map(e[m])
        # 효율 순위 대상: 매출 대상 범위 안에서도 노출(또는 광고비 비중)이 충분한 소재
        if "impressions" in avail and e["impressions"].notna().any():
            a["eff_eligible"] = a["ad_name"].map(e["impressions"]).fillna(0) >= CREATIVE_MIN_IMPRESSIONS
        else:
            es = e["ad_spend"] / e["ad_spend"].sum() * 100 if e["ad_spend"].sum() else e["ad_spend"] * 0
            a["eff_eligible"] = a["ad_name"].map(es).fillna(0) >= CREATIVE_MIN_SPEND_SHARE
    else:
        a["eff_eligible"] = a["eligible"]

    if prev_all is not None and not prev_all.empty:
        prev_all = prev_all[prev_all["ad_name"].notna()]
        if not prev_all.empty:
            p = aggregate(prev_all, ["ad_name"], avail).set_index("ad_name")
            for m in ("ctr", "cpa", "roas", "impressions"):
                if m in p:
                    a[f"{m}_prev"] = a["ad_name"].map(p[m])
            for m in ("ctr", "cpa", "roas"):
                if f"{m}_prev" in a:
                    a[f"{m}_chg_pct"] = [pct_change(c, pv) for c, pv in zip(a[m], a[f"{m}_prev"])]

    keep = [c for c in ["ad_name", "main_platform", "main_campaign_name", "ad_spend", "spend_share_pct", "impressions",
                        "clicks", "conversions", "revenue", "ctr", "cpc", "cvr", "cpa", "roas", "ctr_chg_pct",
                        "cpa_chg_pct", "roas_chg_pct", "impressions_prev", "eligible", "eff_eligible"] if c in a]
    a = a[keep]
    el = a[a["eligible"]]

    drop = ["eligible", "eff_eligible"]

    def rank(metric: str, best: bool) -> list[dict]:
        pool = el if metric == "ctr" else a[a["eff_eligible"]]
        if metric not in pool or pool[metric].isna().all():
            return []
        higher = metric != "cpa"
        asc = (not higher) if best else higher
        r = pool[pool[metric].notna()].sort_values(metric, ascending=asc).head(CREATIVE_TOP_N)
        return to_records(r.drop(columns=drop))

    ranks = {}
    for metric in ("ctr", "cpa", "roas"):
        b, w = rank(metric, True), rank(metric, False)
        if b:
            ranks[metric] = {"best": b, "worst": w}

    fatigue = []
    if "ctr_chg_pct" in a and "impressions_prev" in a:
        f = el[(el["ctr_chg_pct"] <= -FATIGUE_CTR_DROP_PCT) & (el["impressions_prev"] >= CREATIVE_MIN_IMPRESSIONS)]
        fatigue = to_records(f.sort_values("ctr_chg_pct").drop(columns=drop))

    table = a.sort_values("ad_spend", ascending=False).head(CREATIVE_TABLE_ROWS)
    return {
        "available": True,
        "count_total": int(len(a)),
        "count_eligible": int(len(el)),
        "rule": rule + " (ROAS·CPA 순위는 매출 대상 범위 안의 노출 기준)",
        "rows": to_records(table.drop(columns=drop)),
        "hidden_count": max(0, int(len(a)) - CREATIVE_TABLE_ROWS),
        "rank": ranks,
        "fatigue": fatigue,
        "fatigue_rule": f"직전 기간 대비 CTR {FATIGUE_CTR_DROP_PCT:g}% 이상 하락 (양쪽 기간 모두 노출 충분)",
    }


# ── 액션 플랜 ────────────────────────────────────────────────────
def _f(v, kind: str, cur: str = "") -> str:
    if v is None:
        return "N/A"
    if kind == "pct":
        return f"{v:,.1f}%"
    if kind == "pct2":
        return f"{v:,.2f}%"
    if kind == "money2":
        return f"{cur}{v:,.2f}"
    return f"{cur}{v:,.0f}"


def action_plan(rep: dict) -> list[dict]:
    """리포트 결과에서 다음 기간 할 일을 뽑는다. 우선순위: 높음 > 중간 > 낮음."""
    cur = rep["meta"].get("currency", "")
    items: list[dict] = []

    for a in rep.get("anomalies", {}).get("items", []):
        if a["type"] == "budget_overrun":
            items.append({"priority": "높음", "area": "예산", "target": a["campaign"],
                          "action": f"{a['campaign']} 예산 초과 확인 및 일 예산 조정",
                          "reason": f"예산 대비 {_f(a.get('overrun_pct'), 'pct')} 초과"})
            continue
        m = "roas" if a["type"] == "roas_drop" else "cpa"
        kind = "pct" if m == "roas" else "money2"
        driver = (a.get("diagnosis") or {}).get("main_driver")
        check = {"CPC": "입찰가·경쟁 강도와 타깃 범위", "CVR": "랜딩 페이지와 전환 경로", "객단가": "상품 구성·프로모션"}
        hint = next((v for k, v in check.items() if driver and k in driver), "캠페인 설정 변경 이력")
        items.append({"priority": "높음" if a.get("severity") == "high" else "중간", "area": "이상 징후",
                      "target": a["campaign"],
                      "action": f"{a['campaign']} {a['label']} 원인 점검: {hint} 확인",
                      "reason": f"{m.upper()} {_f(a.get('previous'), kind, cur if m == 'cpa' else '')} → "
                                f"{_f(a.get('current'), kind, cur if m == 'cpa' else '')} ({a.get('change_pct'):+.1f}%)"
                                + (f", 주 요인 {driver}" if driver else "")})

    for t in (rep.get("targets") or {}).get("missed", []):
        kind = "pct" if t["metric"] == "roas" else "money2"
        c = cur if t["metric"] == "cpa" else ""
        items.append({"priority": "높음" if (t["achievement_pct"] or 0) < 80 else "중간", "area": "목표",
                      "target": t["name"],
                      "action": f"{t['name']} {t['metric_label']} 목표 미달 대응 계획 수립",
                      "reason": f"목표 {_f(t['target'], kind, c)} 대비 실제 {_f(t['actual'], kind, c)} "
                                f"(달성률 {_f(t['achievement_pct'], 'pct')})"})

    cr = rep.get("creatives") or {}
    for f in cr.get("fatigue", [])[:2]:
        items.append({"priority": "중간", "area": "소재", "target": f["ad_name"],
                      "action": f"소재 '{f['ad_name']}' 교체 또는 새 버전 준비 (소재 피로 의심)",
                      "reason": f"CTR {_f(f.get('ctr'), 'pct2')}, 직전 대비 {f.get('ctr_chg_pct'):+.1f}%"})
    rk = cr.get("rank") or {}
    basis = "roas" if "roas" in rk else ("cpa" if "cpa" in rk else ("ctr" if "ctr" in rk else None))
    if basis:
        kind = {"roas": "pct", "cpa": "money2", "ctr": "pct2"}[basis]
        c = cur if basis == "cpa" else ""
        worst = rk[basis]["worst"][0] if rk[basis]["worst"] else None
        best = rk[basis]["best"][0] if rk[basis]["best"] else None
        if worst and best and worst["ad_name"] != best["ad_name"]:
            items.append({"priority": "중간", "area": "소재", "target": worst["ad_name"],
                          "action": f"효율 최하위 소재 '{worst['ad_name']}' 노출 축소 검토",
                          "reason": f"{basis.upper()} {_f(worst.get(basis), kind, c)} (순위 대상 소재 중 최하위)"})
            items.append({"priority": "낮음", "area": "소재", "target": best["ad_name"],
                          "action": f"효율 최상위 소재 '{best['ad_name']}'의 메시지·형식을 다른 캠페인에 확장 테스트",
                          "reason": f"{basis.upper()} {_f(best.get(basis), kind, c)} (순위 대상 소재 중 최상위)"})

    opt = rep.get("optimization") or {}
    if opt.get("ok"):
        # 이상 징후가 있는 대상은 원인을 확인하기 전까지 예산 확대를 제안하지 않는다
        flagged = {a["campaign"] for a in rep.get("anomalies", {}).get("items", []) if a["type"] != "budget_overrun"}
        moves = [r for r in opt.get("campaigns", []) if r.get("action") in ("확대", "축소")
                 and not (r.get("action") == "확대" and r["campaign"] in flagged)]
        for r in moves[:2]:
            items.append({"priority": "낮음", "area": "예산", "target": r["campaign"],
                          "action": f"{r['campaign']} 예산 {r['action']} 검토 ({r['change_pct']:+.1f}%, 단계적으로)",
                          "reason": f"현재 {_f(r['current_spend'], 'money', cur)} → 제안 {_f(r['proposed_spend'], 'money', cur)}"})

    order = {"높음": 0, "중간": 1, "낮음": 2}
    seen, out = set(), []
    for it in sorted(items, key=lambda x: order[x["priority"]]):
        key = (it["area"], it["target"], it["action"] if it["area"] == "목표" else "")
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out[:ACTION_MAX]
