"""주간·월간 보고서 데이터 생성. HTML과 Google Sheets가 같은 JSON을 쓰므로 수치가 항상 일치한다."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pandas as pd

from . import analysis, config, optimize, planning, scope as scope_mod, store
from .metrics import Period, aggregate, previous

KPI_ROWS = [
    # key, label, kind(money|pct|ratio|count), higher_is_better(None=중립)
    ("ad_spend", "광고비", "money", None),
    ("revenue", "매출", "money", True),
    ("roas", "ROAS", "pct", True),
    ("conversions", "전환수", "count", True),
    ("cpa", "CPA", "money2", False),
    ("clicks", "클릭수", "count", True),
    ("impressions", "노출수", "count", True),
    ("ctr", "CTR", "pct2", True),
    ("cpc", "CPC", "money2", False),
    ("cvr", "CVR", "pct2", True),
]
KIND_LABEL = {"weekly": "주간", "monthly": "월간"}
TABLE_MAX_ROWS = 12      # 이보다 많으면 줄여서 보여 준다
TABLE_SHOW_ROWS = 10


def table_view(rows: list[dict], label: str) -> dict:
    """긴 성과표는 광고비 상위 N개만 보여 주고 나머지는 한 줄로 요약한다 (전체 목록은 JSON·시트 분석 탭에 남음)."""
    if len(rows) <= TABLE_MAX_ROWS:
        return {"rows": rows, "hidden_count": 0}
    by_spend = sorted(rows, key=lambda r: -(r.get("ad_spend") or 0))
    shown, hidden = by_spend[:TABLE_SHOW_ROWS], by_spend[TABLE_SHOW_ROWS:]
    total = sum(r.get("ad_spend") or 0 for r in rows)
    h_spend = sum(r.get("ad_spend") or 0 for r in hidden)
    h_rev = sum(r.get("revenue") or 0 for r in hidden)
    has_rev = any(r.get("revenue") is not None for r in rows)
    return {
        "rows": shown,
        "hidden_count": len(hidden),
        "hidden_spend": round(h_spend, 2),
        "hidden_spend_share_pct": round(h_spend / total * 100, 1) if total else None,
        "hidden_revenue": round(h_rev, 2) if has_rev else None,
        "hidden_roas": round(h_rev / h_spend * 100, 2) if has_rev and h_spend else None,
        "rule": f"{label} {len(rows)}개 중 광고비 상위 {TABLE_SHOW_ROWS}개만 표시",
    }


def build(con, dataset_id: str | None = None, kind: str = "monthly", period: str | None = None,
          currency: str = "", lookback_periods: int | None = None, unit: str = "auto",
          revenue_scope: str = "auto", targets: dict | None = None, work_log: list[str] | None = None) -> dict:
    """targets: 목표 덮어쓰기 {"overall": {"roas": 300, "cpa": 20}} (없으면 저장된 목표 사용).
    work_log: 이번 기간에 담당자가 한 일 (한 줄씩)."""
    freq = "week" if kind == "weekly" else "month"
    a = analysis.analyze(con, dataset_id, freq=freq, period=period, unit=unit, revenue_scope=revenue_scope)
    ukey = a["unit"]["key"] or "campaign_name"
    did = a["dataset"]["dataset_id"]
    avail = set(a["available_columns"])

    kpis = []
    for key, label, fmt, hib in KPI_ROWS:
        reason = a["unavailable_metrics"].get(key) or (None if key in avail or key in config.METRICS else f"{label} 데이터 없음")
        kpis.append({
            "key": key, "label": label, "format": fmt, "higher_is_better": hib,
            "current": (a.get("current") or a["overall"]).get(key),
            "previous": (a.get("previous") or {}).get(key),
            "change_pct": (a.get("change_pct") or {}).get(key),
            "unavailable": reason,
        })
        if key == "roas" and a.get("revenue_scope"):
            sc = a["revenue_scope"]
            kpis.append({
                "key": "roas_scope", "label": "ROAS (매출 대상)", "format": fmt, "higher_is_better": True,
                "current": (a.get("current") or a["overall"]).get("roas_scope"),
                "previous": (a.get("previous") or {}).get("roas_scope"),
                "change_pct": (a.get("change_pct") or {}).get("roas_scope"),
                "unavailable": None,
                "note": f"{sc['dimension']}: {', '.join(sc['included'])}",
            })

    # 예산 시뮬레이션 범위: 최근 N개 기간 (월간 3개월, 주간 4주). 매출 대상 범위가 있으면 그 안에서만
    df_all = store.load_frame(con, did)
    df = df_all[scope_mod.scope_mask(df_all, a.get("revenue_scope"))]
    opt = {"ok": False, "reason": "날짜 정보가 없어 전체 기간 기준으로 계산"}
    if "period" in a:
        n = lookback_periods or (3 if freq == "month" else 4)
        cur = Period(freq, pd.Timestamp(a["period"]["current"]["start"]), pd.Timestamp(a["period"]["current"]["end"]),
                     a["period"]["current"]["label"])
        first = cur
        for _ in range(n - 1):
            first = previous(first)
        scope_df = df[(df["date"] >= first.start) & (df["date"] <= cur.end)]
        scope = f"{first.start:%Y-%m-%d} ~ {min(cur.end, df['date'].max()):%Y-%m-%d} (최근 {n}개 {'월' if freq == 'month' else '주'})"
        opt = optimize.simulate(scope_df, avail, change_pct=0, scope_label=scope, unit=ukey)
    else:
        opt = optimize.simulate(df, avail, change_pct=0, scope_label="전체 기간", unit=ukey)

    # 재배분안(최근 N개 기간 평균)과 이번 기간 이상 징후가 엇갈리는 캠페인 표시
    if opt.get("ok"):
        flagged = {}
        for it in a.get("anomalies", {}).get("items", []):
            flagged.setdefault(it["campaign"], []).append(it["label"])
        opt["warnings"] = [
            f"{r['campaign']}: 기간 평균 효율로는 '{r['action']}' 대상이지만 이번 기간에 {', '.join(flagged[r['campaign']])}이(가) "
            "감지되었습니다. 원인을 확인한 뒤 단계적으로 조정하세요."
            for r in opt["campaigns"] if r["action"] == "확대" and r["campaign"] in flagged]

    # 이번 기간 데이터 (목표 달성률·소재 분석용)
    if "period" in a:
        cp, pp = a["period"]["current"], a["period"]["previous"]
        def _slice(d, per):
            return d[(d["date"] >= pd.Timestamp(per["start"])) & (d["date"] <= pd.Timestamp(per["end"]))]
        cur_all, prev_all, cur_eff = _slice(df_all, cp), _slice(df_all, pp), _slice(df, cp)
    else:
        cur_all, prev_all, cur_eff = df_all, None, df

    tg = targets if targets is not None else planning.load_targets(con, did)
    if not cur_eff.empty:
        ov = aggregate(cur_eff, None, avail).iloc[0]
        overall_actual = {m: (None if pd.isna(ov.get(m)) else round(float(ov[m]), 2)) for m in ("roas", "cpa")}
    else:
        overall_actual = {"roas": None, "cpa": None}
    rows_by_name = {str(r.get("campaign_name")): r for r in a.get("by_campaign", [])}
    rows_by_name.update({str(r.get("platform")): r for r in a.get("by_platform", [])})
    target_res = planning.achievements(tg, overall_actual, rows_by_name,
                                       "매출 대상 캠페인 기준" if a.get("revenue_scope") else None)
    creative_res = planning.creatives(cur_all, prev_all, cur_eff, avail)

    p = a.get("period", {})
    label = p.get("current", {}).get("label", "전체기간")
    meta = {
        "title": f"{KIND_LABEL[kind]} 광고 성과 보고서",
        "kind": kind, "freq": freq,
        "dataset_id": did, "source_file": a["dataset"]["source_file"],
        "period": p.get("current"), "previous_period": p.get("previous"),
        "unit": a["unit"],
        "period_label": label,
        "data_range": p.get("data_range") or [a["dataset"]["date_min"], a["dataset"]["date_max"]],
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "currency": currency,
    }
    meta["report_id"] = f"{did}_{kind}_{re.sub(r'[^0-9A-Za-z-]+', '', label.split(' ')[0]) or 'all'}"
    rep = {
        "meta": meta,
        "kpis": kpis,
        "notes": a["notes"],
        "unavailable_metrics": a["unavailable_metrics"],
        "trend": a.get("trend", []),
        "campaigns": a.get("by_campaign", []),
        "campaigns_view": table_view(a.get("by_campaign", []), "캠페인"),
        "platforms": a.get("by_platform", []),
        "segments": a.get("segments", []),
        "low_performers": a.get("low_performers", []),
        "anomalies": a.get("anomalies") or {"items": [], "thresholds": config.ANOMALY_DEFAULTS,
                                            "skipped": ["날짜가 없어 기간 대비 이상 징후 탐지를 할 수 없습니다."]},
        "optimization": opt,
        "period_info": {k: v for k, v in p.items() if k not in ("current", "previous")},
        "revenue_scope": a.get("revenue_scope"),
        "dimensions": a.get("dimensions", []),
        "targets": target_res,
        "creatives": creative_res,
        "work_log": [w.strip() for w in (work_log or []) if w and w.strip()],
    }
    rep["action_plan"] = planning.action_plan(rep)
    return rep


def save(report: dict, out_dir: Path | None = None) -> Path:
    out_dir = out_dir or config.REPORTS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{report['meta']['report_id']}.json"
    p.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return p


def load(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def brief(report: dict) -> dict:
    """Claude가 분석 문단을 쓰기 위해 읽는 요약본 (토큰 절약)."""
    camp_keys = ["campaign_name", "ad_spend", "revenue", "roas", "roas_chg_pct", "cpa", "cpa_chg_pct", "ctr", "cvr",
                 "spend_share_pct"]
    return {
        "meta": report["meta"],
        "kpis": [{k: v for k, v in x.items() if k in ("label", "current", "previous", "change_pct", "unavailable")}
                 for x in report["kpis"]],
        "notes": report["notes"],
        "campaigns": [{k: c.get(k) for k in camp_keys if k in c}
                      for c in (report.get("campaigns_view") or {"rows": report["campaigns"]})["rows"]],
        "campaigns_hidden": {k: v for k, v in (report.get("campaigns_view") or {}).items() if k != "rows"} or None,
        "platforms": [{k: c.get(k) for k in ["platform", "ad_spend", "roas", "roas_chg_pct", "cpa"] if k in c}
                      for c in report["platforms"]],
        "segments": report["segments"],
        "anomalies": report["anomalies"],
        "optimization": {k: report["optimization"].get(k) for k in ("ok", "reason", "mode", "scope", "totals", "campaigns")},
        "revenue_scope": report.get("revenue_scope"),
        "dimensions": report.get("dimensions", []),
        "targets": report.get("targets"),
        "creatives": {k: v for k, v in (report.get("creatives") or {}).items() if k != "rows"},
        "action_plan": report.get("action_plan", []),
        "work_log": report.get("work_log", []),
    }


# ---- 표시 형식 (HTML/시트 공용) ----

def fmt_value(v, kind: str, currency: str = "") -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "N/A"
    if kind == "money":
        return f"{currency}{v:,.0f}"
    if kind == "money2":
        return f"{currency}{v:,.2f}"
    if kind == "pct":
        return f"{v:,.1f}%"
    if kind == "pct2":
        return f"{v:,.2f}%"
    if kind == "count":
        return f"{v:,.0f}"
    return str(v)


def fmt_change(v) -> str:
    if v is None:
        return "-"
    return f"{v:+.1f}%"


def change_tone(v, higher_is_better) -> str:
    """good | bad | neutral"""
    if v is None or higher_is_better is None or abs(v) < 0.05:
        return "neutral"
    return "good" if (v > 0) == higher_is_better else "bad"
