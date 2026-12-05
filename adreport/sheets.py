"""Google Sheets 기록 계획(sync plan) 생성.

Python은 Google API를 직접 호출하지 않는다. 대신 Google Sheets MCP(mcp-google-sheets)의
`update_cells`, `batch_update` 도구에 그대로 넘길 인자를 단계별 JSON 파일로 만든다.
Claude는 단계 파일을 순서대로 읽어 MCP 도구를 호출하고, 끝나면 `ad-report sheets commit`으로 기록한다.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pandas as pd

from . import config, store
from .report import KPI_ROWS, change_tone

DATA_TAB, PERF_TAB, REPORT_TAB = "Campaign_Data", "Performance_Analysis", "Marketing_Report"
FIXED_IDS = {DATA_TAB: 1001, PERF_TAB: 1002, REPORT_TAB: 1003}
CHUNK_ROWS = 400
REPORT_COLS = 9  # A..I

DATA_HEADER = ["dataset_id", "date", "campaign_name", "platform", "ad_group", "impressions", "clicks",
               "ad_spend", "conversions", "revenue", "budget"]
PERF_HEADER = ["generated_at", "dataset_id", "report_type", "period", "period_start", "period_end", "level", "name",
               "ad_spend", "revenue", "conversions", "clicks", "impressions", "roas_pct", "cpa", "ctr_pct", "cpc",
               "cvr_pct", "roas_chg_pct", "cpa_chg_pct", "segment"]

# 색상 (Sheets API는 0~1 RGB)
def _rgb(h: str) -> dict:
    h = h.lstrip("#")
    return {"red": round(int(h[0:2], 16) / 255, 3), "green": round(int(h[2:4], 16) / 255, 3),
            "blue": round(int(h[4:6], 16) / 255, 3)}

C_TITLE_BG, C_SECTION_BG, C_HEADER_BG, C_TOTAL_BG = _rgb("1f3b63"), _rgb("e8eef7"), _rgb("f1f1ee"), _rgb("f6f6f4")
C_WHITE, C_GOOD, C_BAD, C_MUTED = _rgb("ffffff"), _rgb("006c10"), _rgb("c22f30"), _rgb("666666")
C_GOOD_BG, C_BAD_BG, C_WARN_BG = _rgb("e6f4e8"), _rgb("fbe9e9"), _rgb("fff4dc")

NUMFMT = {
    "money": "#,##0", "money2": "#,##0.00", "count": "#,##0",
    "pct": '#,##0.0"%"', "pct2": '0.00"%"', "chg": '+0.0"%";-0.0"%";0.0"%"', "date": "yyyy-mm-dd",
}


def col_letter(i: int) -> str:  # 0-based
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(v):
    """시트에 넣을 값. None -> 빈 칸. 수식 주입 방지."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@"):
        return "'" + v
    if isinstance(v, float):
        return int(v) if v.is_integer() and abs(v) < 1e15 else round(v, 2)
    return v


# ---- 상태 ----

def tab_state(con, spreadsheet_id: str) -> dict[str, dict]:
    rows = con.execute("SELECT tab, sheet_id, next_row FROM sheet_tabs WHERE spreadsheet_id = ?", (spreadsheet_id,)).fetchall()
    return {t: {"sheet_id": sid, "next_row": nr} for t, sid, nr in rows}


def synced(con, spreadsheet_id: str, tab: str, key: str) -> bool:
    return con.execute("SELECT 1 FROM sheet_sync WHERE spreadsheet_id=? AND tab=? AND key=?",
                       (spreadsheet_id, tab, key)).fetchone() is not None


# ---- 레이아웃 빌더 (Marketing_Report) ----

class Layout:
    def __init__(self, ncols: int = REPORT_COLS):
        self.ncols = ncols
        self.rows: list[list] = []
        self.styles: list[tuple] = []   # (kind, r0, r1, c0, c1, extra)
        self.merges: list[tuple] = []

    @property
    def r(self) -> int:
        return len(self.rows)

    def add(self, values: list, style: str | None = None, merge: bool = False, **extra) -> int:
        row = [_cell(v) for v in values] + [""] * (self.ncols - len(values))
        self.rows.append(row[: self.ncols])
        idx = self.r - 1
        if style:
            self.styles.append((style, idx, idx + 1, 0, self.ncols if merge or style in ("title", "section", "text") else len(values), extra))
        if merge:
            self.merges.append((idx, idx + 1, 0, self.ncols))
        return idx

    def blank(self):
        self.add([])

    def fmt(self, kind: str, r0: int, r1: int, c0: int, c1: int, **extra):
        self.styles.append((kind, r0, r1, c0, c1, extra))


def build_report_layout(rep: dict, narrative_md: str | None) -> Layout:
    L = Layout()
    m = rep["meta"]
    cur = m.get("currency", "")
    L.add([m["title"]], "title", merge=True)
    period = m.get("period")
    sub = (f"기간: {period['label']} ({period['start']} ~ {period['end']})" if period else "기간: 전체") + \
          (f"  |  비교: {m['previous_period']['label']}" if m.get("previous_period") else "") + \
          f"  |  데이터셋: {m['dataset_id']}  |  생성: {m['generated_at']}"
    L.add([sub], "subtitle", merge=True)
    for n in rep.get("notes", []):
        L.add([f"※ {n}"], "note", merge=True)
    L.blank()

    # KPI
    L.add(["핵심 지표 요약"], "section", merge=True)
    L.add(["지표", "이번 기간", "직전 기간", "증감률", "비고"], "header")
    for k in rep["kpis"]:
        if k["unavailable"]:
            L.add([k["label"], "N/A", "N/A", "", k["unavailable"]], None)
            L.fmt("muted", L.r - 1, L.r, 1, 5)
            continue
        idx = L.add([k["label"], k["current"], k["previous"], k["change_pct"], k.get("note", "")])
        L.fmt("num", idx, idx + 1, 1, 3, pattern=NUMFMT[k["format"]])
        L.fmt("num", idx, idx + 1, 3, 4, pattern=NUMFMT["chg"])
        tone = change_tone(k["change_pct"], k["higher_is_better"])
        if tone != "neutral":
            L.fmt(tone, idx, idx + 1, 3, 4)
    L.blank()

    # 목표 대비 달성률
    tg = rep.get("targets") or {}
    if tg.get("set"):
        L.add([f"목표 대비 달성률 ({m['period_label']})" + (f" · {tg['basis']}" if tg.get("basis") else "")], "section", merge=True)
        L.add(["대상", "지표", "목표", "실제", "달성률(%)", "판정"], "header")
        for r in tg["rows"]:
            idx = L.add([r["name"], r["metric_label"], r["target"], r["actual"], r["achievement_pct"], r["status"]])
            L.fmt("num", idx, idx + 1, 2, 4, pattern=NUMFMT["pct" if r["metric"] == "roas" else "money2"])
            L.fmt("num", idx, idx + 1, 4, 5, pattern=NUMFMT["pct"])
            bg = {"달성": "good_bg", "근접": "warn_bg", "미달": "bad_bg"}.get(r["status"])
            if bg:
                L.fmt(bg, idx, idx + 1, 5, 6)
        L.add(["※ 달성률: ROAS는 실제÷목표, CPA는 목표÷실제 (100% 이상 달성, 90~100% 근접)"], "note", merge=True)
        L.blank()

    sc = rep.get("revenue_scope")
    basis = f" · 매출 대상 캠페인 기준 ({sc['dimension']}: {', '.join(sc['included'])})" if sc else ""

    # 캠페인
    if rep["campaigns"]:
        seg = {s["campaign"]: s["segment"] for s in rep.get("segments", [])}
        L.add([f"캠페인별 성과 ({m['period_label']}){basis}"], "section", merge=True)
        L.add(["캠페인", "광고비", "매출", "ROAS(%)", "ROAS 증감", "CPA", "CTR(%)", "CVR(%)", "분류"], "header")
        start = L.r
        view = rep.get("campaigns_view") or {"rows": rep["campaigns"], "hidden_count": 0}
        for c in view["rows"]:
            idx = L.add([c["campaign_name"], c.get("ad_spend"), c.get("revenue"), c.get("roas"), c.get("roas_chg_pct"),
                         c.get("cpa"), c.get("ctr"), c.get("cvr"), seg.get(c["campaign_name"], "")])
            t = change_tone(c.get("roas_chg_pct"), True)
            if t != "neutral":
                L.fmt(t, idx, idx + 1, 4, 5)
            s = seg.get(c["campaign_name"], "")
            if s.startswith("저성과") or "악화" in s:
                L.fmt("bad_bg", idx, idx + 1, 8, 9)
            elif s.startswith("고성과"):
                L.fmt("good_bg", idx, idx + 1, 8, 9)
        if view["hidden_count"]:
            L.add([f"외 {view['hidden_count']}개 캠페인", view.get("hidden_spend"), view.get("hidden_revenue"),
                   view.get("hidden_roas"), None, None, None, None, f"광고비 비중 {view.get('hidden_spend_share_pct')}%"])
            L.fmt("muted", L.r - 1, L.r, 0, 9)
        _numcols(L, start, L.r, ["text", "money", "money", "pct", "chg", "money2", "pct2", "pct2"])
        if view["hidden_count"]:
            L.add([f"※ {view['rule']}. 전체 목록은 Performance_Analysis 탭에 있습니다."], "note", merge=True)
        L.blank()

    if rep["platforms"]:
        L.add([f"플랫폼·채널별 성과{basis}"], "section", merge=True)
        L.add(["플랫폼", "광고비", "매출", "ROAS(%)", "ROAS 증감", "CPA", "CTR(%)", "CVR(%)", "광고비 비중(%)"], "header")
        start = L.r
        for c in rep["platforms"]:
            idx = L.add([c["platform"], c.get("ad_spend"), c.get("revenue"), c.get("roas"), c.get("roas_chg_pct"),
                         c.get("cpa"), c.get("ctr"), c.get("cvr"), c.get("spend_share_pct")])
            t = change_tone(c.get("roas_chg_pct"), True)
            if t != "neutral":
                L.fmt(t, idx, idx + 1, 4, 5)
        _numcols(L, start, L.r, ["text", "money", "money", "pct", "chg", "money2", "pct2", "pct2", "pct"])
        L.blank()

    # 분석 구분별 (국가·목표 등, 데이터에 있을 때만)
    for d in rep.get("dimensions", []):
        L.add([f"{d['dimension']}별 성과 ({m['period_label']}) · {d['basis']} · {d['why']}"], "section", merge=True)
        L.add([d["dimension"], "광고비", "광고비 비중(%)", "매출", "ROAS(%)", "ROAS 증감", "CPA", "비고"], "header")
        start = L.r
        for r in d["rows"]:
            idx = L.add([r["value"], r.get("ad_spend"), r.get("spend_share_pct"), r.get("revenue"), r.get("roas"),
                         r.get("roas_chg_pct"), r.get("cpa"), "매출 대상 아님" if r.get("revenue_target") is False else ""])
            t = change_tone(r.get("roas_chg_pct"), True)
            if t != "neutral":
                L.fmt(t, idx, idx + 1, 5, 6)
            if r.get("revenue_target") is False:
                L.fmt("muted", idx, idx + 1, 0, 8)
        _numcols(L, start, L.r, ["text", "money", "pct", "money", "pct", "chg", "money2"])
        L.blank()

    # 소재별 성과
    cr = rep.get("creatives") or {}
    if cr.get("available"):
        L.add([f"소재별 성과 ({m['period_label']}) · 광고비 상위 {len(cr['rows'])}개 / 전체 {cr['count_total']}개"], "section", merge=True)
        L.add(["소재", "매체", "광고비", "광고비 비중(%)", "CTR(%)", "CTR 증감", "CPC", "CPA", "ROAS(%)"], "header")
        start = L.r
        for c in cr["rows"]:
            idx = L.add([c["ad_name"], c.get("main_platform", ""), c.get("ad_spend"), c.get("spend_share_pct"), c.get("ctr"),
                         c.get("ctr_chg_pct"), c.get("cpc"), c.get("cpa"), c.get("roas")])
            t = change_tone(c.get("ctr_chg_pct"), True)
            if t != "neutral":
                L.fmt(t, idx, idx + 1, 5, 6)
        _numcols(L, start, L.r, ["text", "text", "money", "pct", "pct2", "chg", "money2", "money2", "pct"])
        names = {"ctr": "CTR", "cpa": "CPA", "roas": "ROAS"}
        for metric, v in cr.get("rank", {}).items():
            best = ", ".join(f"{x['ad_name']}({x.get(metric)})" for x in v["best"])
            worst = ", ".join(f"{x['ad_name']}({x.get(metric)})" for x in v["worst"])
            L.add([f"{names[metric]} 상위: {best}  |  하위: {worst}"], "text", merge=True)
        if cr.get("fatigue"):
            L.add(["소재 피로 의심: " + ", ".join(f"{f['ad_name']}(CTR {f.get('ctr_chg_pct'):+.1f}%)" for f in cr["fatigue"][:5])
                   + f"  ({cr['fatigue_rule']})"], "text", merge=True)
            L.fmt("warn_bg", L.r - 1, L.r, 0, REPORT_COLS)
        L.add([f"※ {cr['rule']}"], "note", merge=True)
        L.blank()

    # 이상 징후
    an = rep["anomalies"]
    L.add(["이상 징후"], "section", merge=True)
    if an["items"]:
        L.add(["유형", "대상", "심각도", "이번 기간", "직전/예산", "변화율", "진단"], "header")
        for a in an["items"]:
            if a["type"] == "budget_overrun":
                idx = L.add([a["label"], a["campaign"], _sev(a), a["spend_current"], a["budget"], a["overrun_pct"], a["basis"]])
                L.fmt("num", idx, idx + 1, 3, 5, pattern=NUMFMT["money"])
            else:
                diag = a.get("diagnosis") or {}
                text = (f"[{a['trigger']}] " if a.get("trigger") else "") + \
                    (diag.get("explanation") or (f"주 요인: {diag['main_driver']}" if diag.get("main_driver") else ""))
                if diag.get("factor_change_pct"):
                    text += " (" + ", ".join(f"{k} {v:+.1f}%" for k, v in diag["factor_change_pct"].items() if v is not None) + ")"
                idx = L.add([a["label"], a["campaign"], _sev(a), a["current"], a["previous"], a["change_pct"], text])
                L.fmt("num", idx, idx + 1, 3, 5, pattern=NUMFMT["pct" if a["type"] == "roas_drop" else "money2"])
            L.fmt("num", idx, idx + 1, 5, 6, pattern=NUMFMT["chg"])
            L.fmt("bad", idx, idx + 1, 5, 6)
            L.fmt("bad_bg" if a["severity"] == "high" else "warn_bg", idx, idx + 1, 2, 3)
            L.fmt("wrap", idx, idx + 1, 6, 9)
            L.merges.append((idx, idx + 1, 6, 9))
    else:
        L.add(["임계값을 넘는 이상 징후가 없습니다."], "text", merge=True)
    for s in an.get("skipped", []):
        L.add([f"· {s}"], "note", merge=True)
    L.blank()

    # 예산
    opt = rep["optimization"]
    L.add(["예산 재배분안" + (f" — {opt['mode']}" if opt.get("ok") else "")], "section", merge=True)
    if opt.get("ok"):
        out = "revenue" if opt["basis"] == "roas" else "conversions"
        out_kind = "money" if out == "revenue" else "count"
        L.add([f"기준 데이터: {opt['scope']}"], "subtitle", merge=True)
        L.add([opt.get("unit_label", "캠페인"), "조치", "현재 광고비", "제안 광고비", "변화율", "ROAS(%)" if opt["basis"] == "roas" else "CPA",
               "현재 " + ("매출" if out == "revenue" else "전환"), "예상(선형)", "예상(보수적)"], "header")
        start = L.r
        for r in opt["campaigns"]:
            idx = L.add([r["campaign"], r["action"], r["current_spend"], r["proposed_spend"], r["change_pct"],
                         r.get("roas_pct", r.get("cpa")), r[f"current_{out}"], r[f"expected_{out}_linear"],
                         r[f"expected_{out}_conservative"]])
            if r["action"] != "유지":
                L.fmt("good" if r["change"] > 0 else "bad", idx, idx + 1, 1, 2)
        _numcols(L, start, L.r, ["text", "text", "money", "money", "chg", "pct" if opt["basis"] == "roas" else "money2",
                                 out_kind, out_kind, out_kind])
        t = opt["totals"]
        for label, key in (("합계 (현재)", "before"), ("합계 (제안·선형)", "after_linear"), ("합계 (제안·보수적)", "after_conservative")):
            idx = L.add([label, "", t[key]["ad_spend"], "", "", t[key].get("roas_pct", t[key].get("cpa")), t[key][out]], "total")
            L.fmt("num", idx, idx + 1, 2, 3, pattern=NUMFMT["money"])
            L.fmt("num", idx, idx + 1, 5, 6, pattern=NUMFMT["pct" if opt["basis"] == "roas" else "money2"])
            L.fmt("num", idx, idx + 1, 6, 7, pattern=NUMFMT[out_kind])
        for w in opt.get("warnings", []):
            L.add([f"⚠ {w}"], "text", merge=True)
            L.fmt("warn_bg", L.r - 1, L.r, 0, REPORT_COLS)
        for a in opt["assumptions"]:
            L.add([f"· {a}"], "note", merge=True)
        L.add([f"※ {opt['disclaimer']}"], "note_bold", merge=True)
    else:
        L.add([opt.get("reason", "예산 재배분안을 계산할 수 없습니다.")], "text", merge=True)
    L.blank()

    # 이번 주 한 일 / 다음 주 액션 플랜
    word = "주" if m.get("kind") == "weekly" else "기간"
    L.add([f"이번 {word} 한 일 (담당자 입력)"], "section", merge=True)
    if rep.get("work_log"):
        for w in rep["work_log"]:
            L.add([f"· {w}"], "text", merge=True)
    else:
        L.add(["(입력된 내용 없음)"], "note", merge=True)
    L.blank()
    L.add([f"다음 {word} 액션 플랜 (분석 결과 기반 제안)"], "section", merge=True)
    if rep.get("action_plan"):
        L.add(["우선순위", "영역", "할 일", "", "", "", "근거"], "header")
        for a in rep["action_plan"]:
            idx = L.add([a["priority"], a["area"], a["action"], "", "", "", a["reason"]])
            L.merges.append((idx, idx + 1, 2, 6))
            L.merges.append((idx, idx + 1, 6, 9))
            L.fmt("wrap", idx, idx + 1, 2, 9)
            bg = {"높음": "bad_bg", "중간": "warn_bg"}.get(a["priority"])
            if bg:
                L.fmt(bg, idx, idx + 1, 0, 1)
    else:
        L.add(["특별히 조치할 항목이 없습니다."], "text", merge=True)
    L.blank()

    # 분석 문단
    L.add(["AI 분석 및 개선 전략"], "section", merge=True)
    if narrative_md:
        for kind, text in _md_lines(narrative_md):
            L.add([text], "subhead" if kind == "h" else "text", merge=True)
    else:
        L.add(["(분석 문단 미작성)"], "note", merge=True)
    if rep.get("unavailable_metrics"):
        L.blank()
        L.add(["계산하지 않은 지표: " + "; ".join(f"{k.upper()} - {v}" for k, v in rep["unavailable_metrics"].items())],
              "note", merge=True)
    return L


def _sev(a: dict) -> str:
    return "높음" if a["severity"] == "high" else "보통"


def _numcols(L: Layout, r0: int, r1: int, kinds: list[str]):
    for i, k in enumerate(kinds):
        if k != "text" and r1 > r0:
            L.fmt("num", r0, r1, i, i + 1, pattern=NUMFMT[k])


def _md_lines(text: str) -> list[tuple[str, str]]:
    out = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if s.startswith("#"):
            out.append(("h", s.lstrip("#").strip()))
            continue
        s = re.sub(r"^[-*]\s+", "• ", s)
        s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
        s = re.sub(r"`(.+?)`", r"\1", s)
        out.append(("p", s))
    return out


# ---- batch_update 요청 생성 ----

def _grid(sid, r0, r1, c0, c1):
    return {"sheetId": sid, "startRowIndex": r0, "endRowIndex": r1, "startColumnIndex": c0, "endColumnIndex": c1}


def _repeat(sid, r0, r1, c0, c1, fmt: dict, fields: str):
    return {"repeatCell": {"range": _grid(sid, r0, r1, c0, c1), "cell": {"userEnteredFormat": fmt}, "fields": fields}}


def layout_format_requests(L: Layout, sid: int) -> list[dict]:
    reqs: list[dict] = [
        {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 2, "hideGridlines": True}},
                                   "fields": "gridProperties.frozenRowCount,gridProperties.hideGridlines"}},
        {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 1},
                                       "properties": {"pixelSize": 200}, "fields": "pixelSize"}},
        {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": 1, "endIndex": REPORT_COLS},
                                       "properties": {"pixelSize": 115}, "fields": "pixelSize"}},
        _repeat(sid, 0, L.r, 0, REPORT_COLS, {"textFormat": {"fontSize": 10}, "verticalAlignment": "MIDDLE"},
                "userEnteredFormat(textFormat,verticalAlignment)"),
    ]
    for r0, r1, c0, c1 in L.merges:
        reqs.append({"mergeCells": {"range": _grid(sid, r0, r1, c0, c1), "mergeType": "MERGE_ALL"}})
    for kind, r0, r1, c0, c1, ex in _coalesce(L.styles):
        if kind == "title":
            reqs.append(_repeat(sid, r0, r1, c0, c1, {"backgroundColor": C_TITLE_BG,
                        "textFormat": {"bold": True, "fontSize": 16, "foregroundColor": C_WHITE}},
                                "userEnteredFormat(backgroundColor,textFormat)"))
            reqs.append({"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": r0, "endIndex": r1},
                                                       "properties": {"pixelSize": 40}, "fields": "pixelSize"}})
        elif kind == "subtitle":
            reqs.append(_repeat(sid, r0, r1, c0, c1, {"textFormat": {"foregroundColor": C_MUTED, "fontSize": 9}},
                                "userEnteredFormat.textFormat"))
        elif kind == "section":
            reqs.append(_repeat(sid, r0, r1, c0, c1, {"backgroundColor": C_SECTION_BG, "textFormat": {"bold": True, "fontSize": 12}},
                                "userEnteredFormat(backgroundColor,textFormat)"))
        elif kind == "header":
            reqs.append(_repeat(sid, r0, r1, c0, c1, {"backgroundColor": C_HEADER_BG, "textFormat": {"bold": True},
                                                      "horizontalAlignment": "CENTER"},
                                "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment)"))
        elif kind == "total":
            reqs.append(_repeat(sid, r0, r1, 0, REPORT_COLS, {"backgroundColor": C_TOTAL_BG, "textFormat": {"bold": True}},
                                "userEnteredFormat(backgroundColor,textFormat)"))
        elif kind == "num":
            reqs.append(_repeat(sid, r0, r1, c0, c1, {"numberFormat": {"type": "NUMBER", "pattern": ex["pattern"]}},
                                "userEnteredFormat.numberFormat"))
        elif kind in ("good", "bad"):
            reqs.append(_repeat(sid, r0, r1, c0, c1, {"textFormat": {"bold": True, "foregroundColor": C_GOOD if kind == "good" else C_BAD}},
                                "userEnteredFormat.textFormat"))
        elif kind in ("good_bg", "bad_bg", "warn_bg"):
            bg = {"good_bg": C_GOOD_BG, "bad_bg": C_BAD_BG, "warn_bg": C_WARN_BG}[kind]
            reqs.append(_repeat(sid, r0, r1, c0, c1, {"backgroundColor": bg}, "userEnteredFormat.backgroundColor"))
        elif kind in ("muted", "note"):
            reqs.append(_repeat(sid, r0, r1, c0, c1, {"textFormat": {"foregroundColor": C_MUTED, "fontSize": 9}, "wrapStrategy": "WRAP"},
                                "userEnteredFormat(textFormat,wrapStrategy)"))
        elif kind == "note_bold":
            reqs.append(_repeat(sid, r0, r1, c0, c1, {"textFormat": {"bold": True, "fontSize": 9}, "wrapStrategy": "WRAP"},
                                "userEnteredFormat(textFormat,wrapStrategy)"))
        elif kind == "subhead":
            reqs.append(_repeat(sid, r0, r1, c0, c1, {"textFormat": {"bold": True}}, "userEnteredFormat.textFormat"))
        elif kind in ("text", "wrap"):
            reqs.append(_repeat(sid, r0, r1, c0, c1, {"wrapStrategy": "WRAP"}, "userEnteredFormat.wrapStrategy"))
    # 긴 문단 행은 높이 자동 조정
    reqs.append({"autoResizeDimensions": {"dimensions": {"sheetId": sid, "dimension": "ROWS", "startIndex": 2, "endIndex": L.r}}})
    return reqs


def _coalesce(styles: list[tuple]) -> list[tuple]:
    """같은 종류·같은 열 범위·같은 옵션의 서식이 연속된 행에 있으면 하나로 합친다 (요청 크기 축소)."""
    groups: dict[tuple, list[list]] = {}
    order: list[tuple] = []
    for kind, r0, r1, c0, c1, ex in styles:
        key = (kind, c0, c1, json.dumps(ex, sort_keys=True))
        if key not in groups:
            groups[key] = []
            order.append(key)
        spans = groups[key]
        if spans and spans[-1][1] == r0:
            spans[-1][1] = r1
        else:
            spans.append([r0, r1])
    out = []
    for key in order:
        kind, c0, c1, ex = key
        for r0, r1 in groups[key]:
            out.append((kind, r0, r1, c0, c1, json.loads(ex)))
    return out


def _data_tab_format(sid: int, header: list[str], numfmts: dict[str, str]) -> list[dict]:
    reqs = [
        {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1}},
                                   "fields": "gridProperties.frozenRowCount"}},
        _repeat(sid, 0, 1, 0, len(header), {"backgroundColor": C_HEADER_BG, "textFormat": {"bold": True}},
                "userEnteredFormat(backgroundColor,textFormat)"),
    ]
    for i, h in enumerate(header):
        if h in numfmts:
            typ = "DATE" if numfmts[h] == NUMFMT["date"] else "NUMBER"
            reqs.append({"repeatCell": {
                "range": {"sheetId": sid, "startRowIndex": 1, "startColumnIndex": i, "endColumnIndex": i + 1},
                "cell": {"userEnteredFormat": {"numberFormat": {"type": typ, "pattern": numfmts[h]}}},
                "fields": "userEnteredFormat.numberFormat"}})
    return reqs


DATA_NUMFMT = {"date": NUMFMT["date"], "impressions": NUMFMT["count"], "clicks": NUMFMT["count"],
               "ad_spend": NUMFMT["money2"], "conversions": NUMFMT["count"], "revenue": NUMFMT["money2"], "budget": NUMFMT["money2"]}
PERF_NUMFMT = {"ad_spend": NUMFMT["money"], "revenue": NUMFMT["money"], "conversions": NUMFMT["count"],
               "clicks": NUMFMT["count"], "impressions": NUMFMT["count"], "roas_pct": NUMFMT["pct"], "cpa": NUMFMT["money2"],
               "ctr_pct": NUMFMT["pct2"], "cpc": NUMFMT["money2"], "cvr_pct": NUMFMT["pct2"],
               "roas_chg_pct": NUMFMT["chg"], "cpa_chg_pct": NUMFMT["chg"]}


# ---- 계획 생성 ----

def _perf_rows(rep: dict) -> list[list]:
    m = rep["meta"]
    p = m.get("period") or {}
    base = [m["generated_at"], m["dataset_id"], m["kind"], m["period_label"], p.get("start", ""), p.get("end", "")]
    seg = {s["campaign"]: s["segment"] for s in rep.get("segments", [])}
    k = {x["key"]: x for x in rep["kpis"]}
    rows = [base + ["전체", "전체", k["ad_spend"]["current"], k["revenue"]["current"], k["conversions"]["current"],
                    k["clicks"]["current"], k["impressions"]["current"], k["roas"]["current"], k["cpa"]["current"],
                    k["ctr"]["current"], k["cpc"]["current"], k["cvr"]["current"], k["roas"]["change_pct"],
                    k["cpa"]["change_pct"], ""]]
    for level, items, key in (("캠페인", rep["campaigns"], "campaign_name"), ("플랫폼", rep["platforms"], "platform")):
        for c in items:
            rows.append(base + [level, c[key], c.get("ad_spend"), c.get("revenue"), c.get("conversions"), c.get("clicks"),
                                c.get("impressions"), c.get("roas"), c.get("cpa"), c.get("ctr"), c.get("cpc"), c.get("cvr"),
                                c.get("roas_chg_pct"), c.get("cpa_chg_pct"), seg.get(c[key], "")])
    return [[_cell(v) for v in r] for r in rows]


def plan(con, rep: dict, narrative_md: str | None, spreadsheet_id: str, *, existing: dict[str, int] | None = None,
         fresh: bool = False, include_raw: bool = True, max_raw_rows: int = 5000, out_dir: Path | None = None,
         next_rows: dict[str, int] | None = None) -> dict:
    """existing: 스프레드시트에 실제로 있는 탭 {이름: sheetId} (get_spreadsheet_info 결과). 주면 로컬 상태보다 우선."""
    m = rep["meta"]
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = (out_dir or config.SHEETS_DIR) / run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    state = tab_state(con, spreadsheet_id)
    if existing is not None:
        # 실제 시트 기준으로 상태 보정: 사라진 탭은 잊고, 처음 보는 탭은 등록
        state = {t: s for t, s in state.items() if t in existing}
        for t, sid in existing.items():
            state.setdefault(t, {"sheet_id": sid, "next_row": None})
            state[t]["sheet_id"] = sid
    for t, nr in (next_rows or {}).items():
        if t in state:
            state[t]["next_row"] = int(nr)

    steps: list[dict] = []
    commit: dict = {"spreadsheet_id": spreadsheet_id, "tabs": {}, "sync": []}
    setup: list[dict] = []
    tab_ids: dict[str, int] = {}

    def ensure_tab(title: str, sid: int, rows: int, cols: int) -> tuple[int, int, bool]:
        """(sheetId, 다음 쓰기 행(1-based), 새로 만듦 여부)"""
        if title in state:
            nr = state[title]["next_row"]
            return state[title]["sheet_id"], nr, False
        setup.append({"addSheet": {"properties": {"sheetId": sid, "title": title,
                                                  "gridProperties": {"rowCount": max(rows, 200), "columnCount": max(cols, 26)}}}})
        return sid, 1, True

    # 1) Campaign_Data
    df = store.load_frame(con, m["dataset_id"])
    raw_note = None
    if include_raw and len(df) > max_raw_rows:
        raw_note = (f"원본 {len(df):,}행이 기록 한도({max_raw_rows:,}행)를 넘어 Campaign_Data 기록을 건너뜀. "
                    f"--max-raw-rows로 늘리거나 output/reports의 CSV를 사용하세요.")
        include_raw = False
    data_key = f"dataset:{m['dataset_id']}"
    raw_rows_needed = len(df) + 1
    sid_d, next_d, new_d = ensure_tab(DATA_TAB, FIXED_IDS[DATA_TAB], raw_rows_needed + 100, len(DATA_HEADER))
    tab_ids[DATA_TAB] = sid_d
    if new_d:
        setup += _data_tab_format(sid_d, DATA_HEADER, DATA_NUMFMT)
    write_raw = include_raw and not synced(con, spreadsheet_id, DATA_TAB, data_key)

    # 2) Performance_Analysis
    perf = _perf_rows(rep)
    sid_p, next_p, new_p = ensure_tab(PERF_TAB, FIXED_IDS[PERF_TAB], 1000, len(PERF_HEADER))
    tab_ids[PERF_TAB] = sid_p
    if new_p:
        setup += _data_tab_format(sid_p, PERF_HEADER, PERF_NUMFMT)
    perf_key = f"report:{m['report_id']}:{m['generated_at']}"

    # 3) Marketing_Report (최신본) + 이력 탭
    L = build_report_layout(rep, narrative_md)
    sid_r, _, new_r = ensure_tab(REPORT_TAB, FIXED_IDS[REPORT_TAB], L.r + 50, REPORT_COLS)
    tab_ids[REPORT_TAB] = sid_r
    # A1 표기에서 따옴표가 필요 없도록 영문/숫자/밑줄만 사용
    plabel = re.sub(r"[^0-9A-Za-z]", "", m["period_label"].split(" ")[0])
    hist_title = f"Report_{plabel}_{m['kind']}_{run_id[4:8]}{run_id[9:13]}"
    hist_sid = int(run_id[4:8] + run_id[9:15])   # MMDDHHMMSS: 실행마다 다르고 int32 범위 안
    if fresh:
        setup.append({"deleteSheet": {"sheetId": 0}})

    # 기존 Marketing_Report 초기화 (값/서식/병합 제거)
    if not new_r:
        setup.append({"unmergeCells": {"range": {"sheetId": sid_r}}})
        setup.append({"updateCells": {"range": {"sheetId": sid_r}, "fields": "*"}})
        setup.append({"appendDimension": {"sheetId": sid_r, "dimension": "ROWS", "length": max(L.r, 1)}})

    def add_step(tool: str, args: dict, desc: str):
        n = len(steps) + 1
        f = out_dir / f"step_{n:02d}.json"
        f.write_text(json.dumps({"tool": tool, "args": args}, ensure_ascii=False, default=str, separators=(",", ":")),
                     encoding="utf-8")
        steps.append({"step": n, "tool": tool, "file": str(f), "desc": desc, "bytes": f.stat().st_size})

    add_step("batch_update", {"spreadsheet_id": spreadsheet_id, "requests": setup}, "탭 생성/초기화와 데이터 탭 서식")

    # 원본 데이터 쓰기
    needs_row_check = []
    if write_raw:
        if next_d is None:
            needs_row_check.append(DATA_TAB)
            next_d = 1
        out = df.sort_values(["date", "campaign_name", "platform"], na_position="last").copy()
        out["date"] = out["date"].dt.strftime("%Y-%m-%d")
        values = [[_cell(v) for v in r] for r in out[DATA_HEADER].astype(object).where(out[DATA_HEADER].notna(), None).values.tolist()]
        start_row = next_d
        if start_row == 1:
            values = [DATA_HEADER] + values
        if not new_d:
            add_step("batch_update", {"spreadsheet_id": spreadsheet_id, "requests": [
                {"appendDimension": {"sheetId": sid_d, "dimension": "ROWS", "length": len(values) + 10}}]},
                     f"{DATA_TAB} 행 공간 확보")
        for i in range(0, len(values), CHUNK_ROWS):
            chunk = values[i:i + CHUNK_ROWS]
            r0 = start_row + i
            rng = f"A{r0}:{col_letter(len(DATA_HEADER) - 1)}{r0 + len(chunk) - 1}"
            add_step("update_cells", {"spreadsheet_id": spreadsheet_id, "sheet": DATA_TAB, "range": rng, "data": chunk},
                     f"{DATA_TAB} {rng} ({len(chunk)}행)")
        commit["tabs"][DATA_TAB] = {"sheet_id": sid_d, "next_row": start_row + len(values)}
        commit["sync"].append({"tab": DATA_TAB, "key": data_key, "dataset_id": m["dataset_id"],
                               "start_row": start_row, "end_row": start_row + len(values) - 1})
    else:
        commit["tabs"][DATA_TAB] = {"sheet_id": sid_d, "next_row": next_d}

    # 성과 분석 쓰기
    if next_p is None:
        needs_row_check.append(PERF_TAB)
        next_p = 1
    pvals = ([PERF_HEADER] if next_p == 1 else []) + perf
    if not new_p:
        add_step("batch_update", {"spreadsheet_id": spreadsheet_id, "requests": [
            {"appendDimension": {"sheetId": sid_p, "dimension": "ROWS", "length": len(pvals) + 10}}]}, f"{PERF_TAB} 행 공간 확보")
    rng = f"A{next_p}:{col_letter(len(PERF_HEADER) - 1)}{next_p + len(pvals) - 1}"
    add_step("update_cells", {"spreadsheet_id": spreadsheet_id, "sheet": PERF_TAB, "range": rng, "data": pvals},
             f"{PERF_TAB} {rng} ({len(perf)}행)")
    commit["tabs"][PERF_TAB] = {"sheet_id": sid_p, "next_row": next_p + len(pvals)}
    commit["sync"].append({"tab": PERF_TAB, "key": perf_key, "dataset_id": m["dataset_id"],
                           "start_row": next_p, "end_row": next_p + len(pvals) - 1})

    # 보고서 탭 (최신본 + 이력)
    rng = f"A1:{col_letter(REPORT_COLS - 1)}{L.r}"
    add_step("update_cells", {"spreadsheet_id": spreadsheet_id, "sheet": REPORT_TAB, "range": rng, "data": L.rows},
             f"{REPORT_TAB} 보고서 값 ({L.r}행)")
    # 이력 탭은 완성된 보고서 탭을 복제 (값·서식을 다시 보내지 않음)
    add_step("batch_update", {"spreadsheet_id": spreadsheet_id, "requests": layout_format_requests(L, sid_r) + [
        {"duplicateSheet": {"sourceSheetId": sid_r, "newSheetId": hist_sid, "newSheetName": hist_title,
                            "insertSheetIndex": 3}}]},
             f"{REPORT_TAB} 보고서 서식 + 이력 탭 {hist_title} 복제")
    commit["tabs"][REPORT_TAB] = {"sheet_id": sid_r, "next_row": L.r + 1}
    commit["tabs"][hist_title] = {"sheet_id": hist_sid, "next_row": L.r + 1}

    (out_dir / "commit.json").write_text(json.dumps(commit, ensure_ascii=False, indent=2), encoding="utf-8")
    plan_obj = {
        "run_dir": str(out_dir), "spreadsheet_id": spreadsheet_id,
        "url": f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit",
        "steps": steps, "history_tab": hist_title,
        "raw_data": "기록" if write_raw else ("이미 기록됨(건너뜀)" if include_raw else "건너뜀"),
        "notes": [n for n in [raw_note] if n],
        "needs_row_check": needs_row_check,
        "commit_cmd": f"ad-report sheets commit --run {out_dir}",
    }
    if needs_row_check:
        plan_obj["notes"].append(
            f"{needs_row_check} 탭은 이미 있지만 마지막 행을 알 수 없습니다. get_sheet_data로 A열 길이를 확인한 뒤 "
            "`--next-rows '{\"탭\": 다음행}'`으로 계획을 다시 만드세요.")
    (out_dir / "plan.json").write_text(json.dumps(plan_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return plan_obj


def commit_run(con, run_dir: str | Path) -> dict:
    c = json.loads((Path(run_dir) / "commit.json").read_text(encoding="utf-8"))
    sid = c["spreadsheet_id"]
    now = datetime.now().isoformat(timespec="seconds")
    with con:
        for tab, s in c["tabs"].items():
            con.execute("INSERT OR REPLACE INTO sheet_tabs VALUES (?,?,?,?)", (sid, tab, s["sheet_id"], s["next_row"]))
        for s in c["sync"]:
            con.execute("INSERT INTO sheet_sync VALUES (?,?,?,?,?,?,?)",
                        (sid, s["tab"], s["dataset_id"], s["key"], s["start_row"], s["end_row"], now))
    store.set_setting(con, "spreadsheet_id", sid)
    return {"ok": True, "spreadsheet_id": sid, "tabs": list(c["tabs"])}
