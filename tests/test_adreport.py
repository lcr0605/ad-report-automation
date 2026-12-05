import json
import re
from pathlib import Path

import pandas as pd
import pytest

from adreport import config, html_report, ingest, mapper, metrics, optimize, report, sheets, store, validate
from adreport.analysis import analyze

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "MAPPINGS_DIR", tmp_path / "mappings")
    monkeypatch.setattr(config, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(config, "SHEETS_DIR", tmp_path / "sheets")
    return store.connect()


def load(con, name, platform=None):
    rf = ingest.read_csv(FIX / name)
    sug = mapper.suggest_mapping(rf.df)
    df, rep = validate.clean(rf.df, sug["mapping"], platform_default=platform)
    did = store.make_dataset_id(name, rf.sha256)
    store.save_dataset(con, df, dataset_id=did, source_file=name, sha=rf.sha256, mapping=sug["mapping"], validation=rep)
    return did, rf, sug, df, rep


# ---- 매핑 ----

EXPECTED = {
    "sample_marketing.csv": {"date": "date", "campaign": "campaign_name", "channel": "platform", "spend": "ad_spend",
                             "revenue": "revenue", "conversions": "conversions", "clicks": "clicks",
                             "impressions": "impressions"},
    "meta_ads_kr.csv": {"보고 시작": "date", "캠페인 이름": "campaign_name", "지출 금액 (KRW)": "ad_spend", "노출": "impressions",
                        "링크 클릭": "clicks", "구매": "conversions", "구매 전환값": "revenue", "CTR(링크 클릭률)": None},
    "google_ads.csv": {"Day": "date", "Campaign": "campaign_name", "Impr.": "impressions", "Clicks": "clicks",
                       "Cost": "ad_spend", "Conversions": "conversions", "Conv. value": "revenue", "CTR": None,
                       "Avg. CPC": None},
    "minimal_no_date.tsv": {"Campaign Name": "campaign_name", "Ad Cost": "ad_spend", "Click": "clicks",
                            "Impression": "impressions", "Leads": "conversions"},
}


@pytest.mark.parametrize("name", list(EXPECTED))
def test_auto_mapping(name):
    rf = ingest.read_csv(FIX / name)
    sug = mapper.suggest_mapping(rf.df)
    for src, std in EXPECTED[name].items():
        assert sug["mapping"][src] == std, (src, sug["mapping"][src])
    assert not sug["missing_required"]


def test_derived_columns_ignored_and_conflicts_flagged():
    df = pd.DataFrame({"Results": ["1"], "Purchases": ["2"], "Cost per result": ["3"], "Spend": ["4"], "ROAS": ["5"]})
    sug = mapper.suggest_mapping(df)
    status = {c["source"]: c["status"] for c in sug["columns"]}
    assert status["Cost per result"] == "ignored" and status["ROAS"] == "ignored"
    assert "needs_review" in (status["Results"], status["Purchases"])   # 둘 다 conversions 후보


def test_mapping_validation_rejects_duplicates():
    with pytest.raises(ValueError):
        mapper.validate_mapping({"a": "ad_spend", "b": "ad_spend"}, ["a", "b"])


# ---- 읽기 / 검증 ----

def test_read_meta_export_cp949_with_total_row():
    rf = ingest.read_csv(FIX / "meta_ads_kr.csv")
    assert rf.encoding == "cp949"
    assert any("합계" in n for n in rf.notes)
    assert list(rf.df.columns)[0] == "보고 시작"


def test_google_title_rows_skipped():
    rf = ingest.read_csv(FIX / "google_ads.csv")
    assert rf.skipped_rows == 2 and rf.df.columns[0] == "Day"


def test_clean_meta_negative_duplicate_currency(env):
    rf = ingest.read_csv(FIX / "meta_ads_kr.csv")
    sug = mapper.suggest_mapping(rf.df)
    df, rep = validate.clean(rf.df, sug["mapping"])
    assert rep["dropped"] == {"negative_value_rows": 1, "exact_duplicates": 1}
    assert len(df) == len(rf.df) - 2
    assert df["ad_spend"].dtype == float and (df["ad_spend"] > 0).all()
    assert df["date"].min() == pd.Timestamp("2025-03-01")


def test_parse_number_and_date():
    s = validate.parse_number(pd.Series(["₩1,234", "(500)", "12.5%", "abc", None, "￦2,000원"]))
    assert s.tolist()[:3] == [1234.0, -500.0, 12.5] and pd.isna(s[3]) and pd.isna(s[4]) and s[5] == 2000.0
    d = validate.parse_date(pd.Series(["2025년 3월 1일", "2025. 3. 2.", "2025-03-03"]))
    assert d.dt.strftime("%Y-%m-%d").tolist() == ["2025-03-01", "2025-03-02", "2025-03-03"]


def test_missing_required_column_blocks_ingest():
    df = pd.DataFrame({"campaign": ["a"], "clicks": ["1"]})
    _, rep = validate.clean(df, {"campaign": "campaign_name", "clicks": "clicks"})
    assert rep["ok"] is False and "ad_spend" in rep["issues"][0]


# ---- 지표 ----

def test_metrics_null_when_missing_or_zero():
    agg = pd.DataFrame({"ad_spend": [100.0, 0.0], "clicks": [0.0, 10.0], "impressions": [1000.0, 100.0],
                        "conversions": [5.0, 0.0]})
    out = metrics.add_metrics(agg, {"ad_spend", "clicks", "impressions", "conversions"})
    assert out["roas"].isna().all()          # 매출 컬럼 없음
    assert pd.isna(out.loc[0, "cpc"])        # 클릭 0
    assert out.loc[0, "cpa"] == 20.0
    assert pd.isna(out.loc[1, "cpa"])        # 전환 0


def test_analysis_totals_match_raw_csv(env):
    did, rf, *_ = load(env, "sample_marketing.csv")
    raw = pd.read_csv(FIX / "sample_marketing.csv")
    res = analyze(env, did)
    assert res["overall"]["ad_spend"] == pytest.approx(raw["spend"].sum(), abs=0.01)
    assert res["overall"]["roas"] == pytest.approx(raw["revenue"].sum() / raw["spend"].sum() * 100, abs=0.01)
    assert res["period"]["current"]["label"] == "2025-05"       # 오늘이 아니라 데이터 마지막 날짜 기준
    may = raw[raw["date"].str.startswith("2025-05")]
    assert res["current"]["ad_spend"] == pytest.approx(may["spend"].sum(), abs=0.01)


def test_no_date_dataset(env):
    did, *_ = load(env, "minimal_no_date.tsv")
    res = analyze(env, did)
    assert "period" not in res and res["overall"]["roas"] is None
    assert "roas" in res["unavailable_metrics"]
    rep = report.build(env, did)
    assert rep["anomalies"]["skipped"]


# ---- 이상 징후 ----

def test_sustained_drop_detected_on_meta(env):
    did, *_ = load(env, "meta_ads_kr.csv", platform="Meta Ads")
    res = analyze(env, did, freq="week")
    items = res["anomalies"]["items"]
    assert any(i["campaign"] == "신규 고객 확보" for i in items)
    assert all(i.get("diagnosis") is None or "main_driver" in i["diagnosis"] for i in items)


def test_budget_overrun_from_budgets_table(env):
    did, *_ = load(env, "sample_marketing.csv")
    store.import_budgets(env, pd.DataFrame({"campaign_name": ["Partner Co-op"], "month": ["2025-05"], "budget": [1000.0]}), did)
    res = analyze(env, did)
    over = [i for i in res["anomalies"]["items"] if i["type"] == "budget_overrun"]
    assert over and over[0]["campaign"] == "Partner Co-op" and over[0]["overrun_pct"] > 0


# ---- 예산 최적화 ----

def test_reallocation_preserves_total(env):
    did, *_ = load(env, "sample_marketing.csv")
    df = store.load_frame(env, did)
    res = optimize.simulate(df, set(store.get_dataset(env, did)["available_columns"]), change_pct=0)
    t = res["totals"]
    assert t["after_linear"]["ad_spend"] == pytest.approx(t["before"]["ad_spend"], rel=1e-6)
    for r in res["campaigns"]:
        assert r["change_pct"] <= 30.0 + 1e-6 and r["change_pct"] >= -50.0 - 1e-6
    assert "보장하지 않습니다" in res["disclaimer"]


def test_cut_20_percent_starts_with_least_efficient(env):
    did, *_ = load(env, "sample_marketing.csv")
    df = store.load_frame(env, did)
    res = optimize.simulate(df, set(store.get_dataset(env, did)["available_columns"]), change_pct=-20)
    t = res["totals"]
    assert t["after_linear"]["ad_spend"] == pytest.approx(t["before"]["ad_spend"] * 0.8, rel=1e-6)
    camps = sorted(res["campaigns"], key=lambda r: r["roas_pct"])
    assert camps[0]["action"] == "축소" and camps[-1]["action"] == "유지"


def test_optimize_falls_back_to_cpa_without_revenue(env):
    did, *_ = load(env, "minimal_no_date.tsv")
    df = store.load_frame(env, did)
    res = optimize.simulate(df, set(store.get_dataset(env, did)["available_columns"]))
    assert res["ok"] and res["basis"] == "conversions_per_spend"


# ---- 보고서 / HTML / Sheets ----

def test_html_report(env, tmp_path):
    did, *_ = load(env, "sample_marketing.csv")
    rep = report.build(env, did, currency="$")
    p = html_report.render(rep, "## 핵심 요약\n- 테스트 **문단**", tmp_path / "r.html")
    html = p.read_text(encoding="utf-8")
    spend = next(k for k in rep["kpis"] if k["key"] == "ad_spend")["current"]
    assert f"${spend:,.0f}" in html
    assert "<strong>문단</strong>" in html and "보장하지 않습니다" in html


def test_html_shows_na_for_missing_metrics(env, tmp_path):
    did, *_ = load(env, "minimal_no_date.tsv")
    html = html_report.render(report.build(env, did), None, tmp_path / "m.html").read_text(encoding="utf-8")
    assert "N/A" in html and "매출 데이터 없음" in html


def test_sheets_plan_structure(env):
    did, *_ = load(env, "sample_marketing.csv")
    rep = report.build(env, did)
    plan = sheets.plan(env, rep, "## 요약\n- 테스트", "SHEET123", fresh=True)
    steps = [json.loads(Path(s["file"]).read_text(encoding="utf-8")) for s in plan["steps"]]
    assert steps[0]["tool"] == "batch_update"
    raw_rows = sum(len(s["args"]["data"]) for s in steps if s["tool"] == "update_cells" and s["args"]["sheet"] == "Campaign_Data")
    assert raw_rows == 1000 + 1   # 헤더 포함
    for s in steps:
        if s["tool"] == "update_cells":
            m = re.match(r"A(\d+):([A-Z]+)(\d+)$", s["args"]["range"])
            assert int(m.group(3)) - int(m.group(1)) + 1 == len(s["args"]["data"])
    assert re.fullmatch(r"[A-Za-z0-9_]+", plan["history_tab"])
    ids = [r["addSheet"]["properties"]["sheetId"] for r in steps[0]["args"]["requests"] if "addSheet" in r]
    assert all(0 < i < 2 ** 31 for i in ids)
    # 같은 데이터셋을 다시 기록하면 원본은 건너뜀
    sheets.commit_run(env, plan["run_dir"])
    plan2 = sheets.plan(env, rep, None, "SHEET123")
    assert plan2["raw_data"].startswith("이미")
    assert not any("addSheet" in r and r["addSheet"]["properties"]["title"] == "Campaign_Data"
                   for r in json.loads(Path(plan2["steps"][0]["file"]).read_text())["args"]["requests"])


def test_formula_injection_escaped():
    assert sheets._cell("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert sheets._cell(3.0) == 3 and sheets._cell(None) == ""


# ---- 기간·분석 단위 ----

def test_partial_latest_period_falls_back_to_previous():
    dates = pd.date_range("2025-01-01", "2025-03-02", freq="D")
    df = pd.DataFrame({"date": dates})
    cur, prev, info = metrics.resolve_period(df, "month")
    assert cur.label == "2025-02" and info.get("fallback_from_partial")
    cur2, _, _ = metrics.resolve_period(df, "month", "2025-03")      # 명시하면 그대로
    assert cur2.label == "2025-03"


def test_unit_switches_to_channel_when_campaigns_do_not_continue():
    rows = []
    for m, q in (("2024-01", "Q1a"), ("2024-02", "Q1b")):            # 매달 캠페인 이름이 바뀜
        for ch in ("Search", "Social"):
            rows.append({"date": pd.Timestamp(m + "-05"), "campaign_name": f"{ch}-{q}", "platform": ch, "ad_spend": 100.0})
    df = pd.DataFrame(rows)
    cur = metrics.period_of(pd.Timestamp("2024-02-05"), "month")
    key, why = metrics.choose_unit(df, {"date", "campaign_name", "platform", "ad_spend"}, cur)
    assert key == "platform" and "채널" in why
    key2, _ = metrics.choose_unit(df, {"date", "campaign_name", "platform", "ad_spend"}, cur, prefer="campaign")
    assert key2 == "campaign_name"


def test_precomputed_ratio_columns_are_not_averaged(env, tmp_path):
    # 행별 ROAS를 평균하면 틀린다: 큰 캠페인 ROAS 1, 작은 캠페인 ROAS 9 -> 평균 5, 실제 1.8
    f = tmp_path / "ratios.csv"
    f.write_text("date,campaign,spend,revenue,ROAS\n2025-01-01,A,900,900,1.0\n2025-01-01,B,100,900,9.0\n")
    rf = ingest.read_csv(f)
    sug = mapper.suggest_mapping(rf.df)
    assert sug["mapping"]["ROAS"] is None
    df, rep = validate.clean(rf.df, sug["mapping"])
    store.save_dataset(env, df, dataset_id="r", source_file="r.csv", sha="x", mapping=sug["mapping"], validation=rep)
    assert analyze(env, "r")["overall"]["roas"] == 180.0


# ---- 분석 문단 수치 검증 ----

from adreport import verify, verify_eval  # noqa: E402
from adreport import cli  # noqa: E402


def _narrative(rep):
    k = {x["key"]: x for x in rep["kpis"]}
    c0, c1 = rep["campaigns"][0], rep["campaigns"][1]
    return "\n".join([
        "## 핵심 요약",
        f"- 광고비는 ${k['ad_spend']['current']:,.0f}이고 ROAS는 {k['roas']['current']:.1f}%입니다.",
        f"- 매출은 ${k['revenue']['current']:,.0f}입니다.",
        f"- **{c0['campaign_name']}**: ROAS {c0['roas']:.1f}%, CPA ${c0['cpa']:.2f}.",
        f"- **{c1['campaign_name']}**: ROAS {c1['roas']:.1f}%로 광고비 비중은 {c1['spend_share_pct']:.1f}%입니다.",
        "1. 최근 3개월(2024-10-01 ~ 2024-12-31)을 기준으로 주 10~20%씩 늘립니다.",
    ]), c0, c1


def test_verify_accepts_correct_numbers(env):
    did, *_ = load(env, "sample_marketing.csv")
    rep = report.build(env, did, currency="$")
    nar, *_ = _narrative(rep)
    v = verify.verify(rep, nar)
    assert v["ok"] and v["verified"] == v["total"] >= 7
    assert v["counts"]["suggestion"] == 2          # 10~20%씩은 제안 수치로 제외


def test_verify_blocks_wrong_value_and_suggests_correct(env):
    did, *_ = load(env, "sample_marketing.csv")
    rep = report.build(env, did, currency="$")
    nar, c0, _ = _narrative(rep)
    wrong = f"{c0['roas'] * 1.2:.1f}%"
    v = verify.verify(rep, nar.replace(f"ROAS {c0['roas']:.1f}%", f"ROAS {wrong}", 1))
    assert not v["ok"]
    issue = next(i for i in v["issues"] if i["blocking"])
    assert issue["status"] == "mismatch" and issue["entity"] == c0["campaign_name"]
    assert any(f"{c0['roas']:,.1f}%" in e for e in issue["expected"])


def test_verify_blocks_value_attributed_to_wrong_campaign(env):
    did, *_ = load(env, "sample_marketing.csv")
    rep = report.build(env, did, currency="$")
    _, c0, c1 = _narrative(rep)
    v = verify.verify(rep, f"- {c1['campaign_name']}: ROAS {c0['roas']:.1f}%입니다.")
    assert not v["ok"] and v["issues"][0]["status"] == "entity_error"


def test_verify_detection_rate_with_injected_errors(env):
    did, *_ = load(env, "sample_marketing.csv")
    rep = report.build(env, did, currency="$")
    nar, *_ = _narrative(rep)
    r = verify_eval.evaluate(rep, nar)
    assert r["false_positive_blocking"] == 0
    assert r["total"]["cases"] >= 15 and r["total"]["detect_rate"] >= 95


def test_html_and_sheets_blocked_when_numbers_wrong(env, tmp_path):
    did, *_ = load(env, "sample_marketing.csv")
    rep = report.build(env, did, currency="$")
    rpath = report.save(rep)
    nar, c0, _ = _narrative(rep)
    bad = tmp_path / "bad.md"
    bad.write_text(nar.replace(f"ROAS {c0['roas']:.1f}%", f"ROAS {c0['roas'] * 2:.1f}%", 1), encoding="utf-8")
    assert cli.main(["html", "--report", str(rpath), "--narrative", str(bad), "--out", str(tmp_path / "x.html")]) == 1
    assert not (tmp_path / "x.html").exists()
    assert cli.main(["sheets", "plan", "--report", str(rpath), "--narrative", str(bad), "--spreadsheet", "S"]) == 1
    good = tmp_path / "good.md"
    good.write_text(nar, encoding="utf-8")
    assert cli.main(["html", "--report", str(rpath), "--narrative", str(good), "--out", str(tmp_path / "y.html")]) == 0
    assert "수치 검증:" in (tmp_path / "y.html").read_text(encoding="utf-8")


def test_day_first_dates_inferred_per_column():
    # 값마다 따로 추측하면 08/04는 8월 4일, 28/04는 4월 28일로 섞인다
    s = pd.Series(["08/04/2023", "28/04/2025", "01/12/2024"])
    got = validate.parse_date(s).dt.strftime("%Y-%m-%d").tolist()
    assert got == ["2023-04-08", "2025-04-28", "2024-12-01"]
    assert validate.parse_date(pd.Series(["04/08/2023", "12/28/2025"])).dt.month.tolist() == [4, 12]


# ---- 분석 구분 컬럼 · 매출 대상 범위 ----

def _multi_objective_csv(path, reach_revenue=0.0):
    rows = []
    days = pd.date_range("2025-01-01", "2025-03-31", freq="D")
    for i, d in enumerate(days):
        for ch in ("Meta", "Google"):
            for obj in ("Reach", "Sales"):
                for country in ("KR", "JP"):
                    spend = 100 + (i % 7) * 5 + (30 if ch == "Google" else 0)
                    rev = (spend * (5 if ch == "Google" else 2)) if obj == "Sales" else reach_revenue
                    rows.append({"date": d.strftime("%Y-%m-%d"), "weekday": d.strftime("%a"), "channel": ch,
                                 "campaign": f"{ch}_{obj}_{d:%b}", "objective": obj, "country": country,
                                 "row_id": f"R{len(rows)}", "spend": spend, "clicks": 50, "impressions": 1000,
                                 "conversions": 5 if obj == "Sales" else 0, "revenue": rev})
    pd.DataFrame(rows).to_csv(path, index=False)


def _ingest_with_dims(con, path):
    rf = ingest.read_csv(path)
    sug = mapper.suggest_mapping(rf.df)
    dims = [d["source"] for d in sug["dimensions"]]
    df, rep = validate.clean(rf.df, sug["mapping"], dimensions=dims)
    did = store.make_dataset_id(path.name, rf.sha256)
    store.save_dataset(con, df, dataset_id=did, source_file=path.name, sha=rf.sha256, mapping=sug["mapping"], validation=rep)
    return did, dims


def test_dimension_columns_detected_by_value_properties(tmp_path):
    p = tmp_path / "multi.csv"
    _multi_objective_csv(p)
    sug = mapper.suggest_mapping(ingest.read_csv(p).df)
    dims = {d["source"] for d in sug["dimensions"]}
    assert dims == {"objective", "country"}        # weekday(날짜로 결정), row_id(ID), 숫자 컬럼은 제외


def test_revenue_scope_excludes_structural_zero_revenue_groups(env, tmp_path):
    p = tmp_path / "multi.csv"
    _multi_objective_csv(p)
    did, _ = _ingest_with_dims(env, p)
    rep = report.build(env, did, currency="$")
    sc = rep["revenue_scope"]
    assert sc["dimension"] == "objective" and sc["excluded"] == ["Reach"] and sc["included"] == ["Sales"]
    k = {x["key"]: x for x in rep["kpis"]}
    assert k["roas_scope"]["current"] > k["roas"]["current"]          # 인지도 광고비를 빼면 ROAS가 올라감
    assert rep["dimensions"][0]["dimension"] == "objective"
    assert {r["value"]: r["revenue_target"] for r in rep["dimensions"][0]["rows"]} == {"Reach": False, "Sales": True}
    # 예산 재배분·채널표는 매출 대상(Sales)만으로 계산
    sales_spend = store.load_frame(env, did).pipe(lambda d: d[d["dim:objective"] == "Sales"])
    assert rep["optimization"]["totals"]["before"]["ad_spend"] <= sales_spend["ad_spend"].sum() + 1e-6
    html = html_report.render(rep, None, tmp_path / "r.html").read_text(encoding="utf-8")
    assert "ROAS (매출 대상)" in html and "objective별 성과" in html and "매출 대상 아님" in html


def test_no_revenue_scope_when_every_group_has_revenue(env, tmp_path):
    p = tmp_path / "multi.csv"
    _multi_objective_csv(p, reach_revenue=10.0)
    did, _ = _ingest_with_dims(env, p)
    rep = report.build(env, did, currency="$")
    assert rep["revenue_scope"] is None
    assert not any(x["key"] == "roas_scope" for x in rep["kpis"])
    assert rep["dimensions"]                                          # 구분별 표는 그대로 제공


def test_long_campaign_table_is_shortened_with_summary_row(env, tmp_path):
    p = tmp_path / "multi.csv"
    _multi_objective_csv(p)
    did, _ = _ingest_with_dims(env, p)
    rows = [{"campaign_name": f"C{i}", "ad_spend": float(100 - i), "revenue": float(200 - i)} for i in range(30)]
    v = report.table_view(rows, "캠페인")
    assert len(v["rows"]) == report.TABLE_SHOW_ROWS and v["hidden_count"] == 30 - report.TABLE_SHOW_ROWS
    assert v["rows"][0]["campaign_name"] == "C0"                          # 광고비 큰 순
    assert v["hidden_spend"] == sum(100 - i for i in range(10, 30))
    assert report.table_view(rows[:5], "캠페인")["hidden_count"] == 0       # 짧으면 그대로
    rep = report.build(env, did, currency="$")
    html = html_report.render(rep, None, tmp_path / "r.html").read_text(encoding="utf-8")
    assert "ROAS 증감" in html or rep["campaigns_view"]["hidden_count"] == 0


# ---- 목표 달성률 · 소재별 성과 · 액션 플랜 ----

def _creative_csv(tmp_path):
    rows = []
    days = [(str(dt.date()), 0 if dt < pd.Timestamp("2025-05-12") else 1)
            for dt in pd.date_range("2025-05-05", "2025-05-18")]
    for d, wk in days:
        for ad, imp, clk, sp, cv, rev in (("A_신규", 10000, 300, 100, 10, 500), ("B_할인", 10000, 100, 100, 2, 100),
                                          ("C_후기", 10000, 200 if wk == 0 else 80, 100, 5, 300), ("D_소량", 100, 5, 1, 0, 0)):
            rows.append({"date": d, "campaign": "Spring", "channel": "Meta", "ad_name": ad, "impressions": imp,
                         "clicks": clk, "spend": sp, "conversions": cv, "revenue": rev})
    p = tmp_path / "creative.csv"
    pd.DataFrame(rows).to_csv(p, index=False)
    return p


def _load_path(con, p):
    rf = ingest.read_csv(p)
    sug = mapper.suggest_mapping(rf.df)
    df, rep = validate.clean(rf.df, sug["mapping"])
    did = store.make_dataset_id(p.name, rf.sha256)
    store.save_dataset(con, df, dataset_id=did, source_file=p.name, sha=rf.sha256, mapping=sug["mapping"], validation=rep)
    return did, sug


def test_ad_name_column_mapped_and_stored(env, tmp_path):
    did, sug = _load_path(env, _creative_csv(tmp_path))
    assert sug["mapping"]["ad_name"] == "ad_name"
    df = store.load_frame(env, did)
    assert set(df["ad_name"]) == {"A_신규", "B_할인", "C_후기", "D_소량"}


def test_target_achievement_roas_and_cpa(env):
    from adreport import planning
    res = planning.achievements({"overall": {"roas": 200, "cpa": 10}}, {"roas": 190.0, "cpa": 20.0}, {}, None)
    by = {r["metric"]: r for r in res["rows"]}
    assert by["roas"]["achievement_pct"] == 95.0 and by["roas"]["status"] == "근접"
    assert by["cpa"]["achievement_pct"] == 50.0 and by["cpa"]["status"] == "미달"   # 낮을수록 좋은 지표
    assert [m["metric"] for m in res["missed"]] == ["cpa"]
    assert planning.achievements({}, {}, {}, None)["set"] is False


def test_creatives_rank_fatigue_and_action_plan(env, tmp_path):
    from adreport import planning
    did, _ = _load_path(env, _creative_csv(tmp_path))
    planning.save_targets(env, did, roas=500)
    rep = report.build(env, did, kind="weekly", work_log=["소재 C 문구 수정", " "])
    cr = rep["creatives"]
    assert cr["available"] and cr["count_total"] == 4 and cr["count_eligible"] == 3   # D는 노출 부족
    assert cr["rank"]["ctr"]["best"][0]["ad_name"] == "A_신규"
    assert cr["rank"]["roas"]["worst"][0]["ad_name"] == "B_할인"
    assert [f["ad_name"] for f in cr["fatigue"]] == ["C_후기"]                       # CTR 2% -> 0.8%
    assert rep["targets"]["set"] and rep["targets"]["rows"][0]["status"] == "미달"
    areas = [a["area"] for a in rep["action_plan"]]
    assert "목표" in areas and "소재" in areas
    assert rep["action_plan"][0]["priority"] == "높음"
    assert rep["work_log"] == ["소재 C 문구 수정"]


def test_new_sections_render_and_verify(env, tmp_path):
    from adreport import planning, verify
    did, _ = _load_path(env, _creative_csv(tmp_path))
    planning.save_targets(env, did, roas=500)
    rep = report.build(env, did, kind="weekly", work_log=["입찰가 조정"])
    html = html_report.render(rep, None, tmp_path / "r.html").read_text(encoding="utf-8")
    for text in ("목표 대비 달성률", "소재별 성과", "다음 주 액션 플랜", "입찰가 조정", "C_후기"):
        assert text in html
    L = sheets.build_report_layout(rep, None)
    flat = " ".join(str(v) for row in L.rows for v in row)
    assert "소재별 성과" in flat and "액션 플랜" in flat
    t = rep["targets"]["rows"][0]
    ok = verify.verify(rep, f"전체 ROAS 목표 달성률은 {t['achievement_pct']}%입니다. C_후기 CTR은 "
                            f"{rep['creatives']['fatigue'][0]['ctr']}%로 떨어졌습니다.")
    assert ok["ok"], ok["issues"]
    bad = verify.verify(rep, f"전체 ROAS 목표 달성률은 {t['achievement_pct'] + 7}%입니다.")
    assert not bad["ok"]


def test_action_plan_skips_budget_increase_for_flagged_unit():
    from adreport import planning
    rep = {"meta": {"currency": ""},
           "anomalies": {"items": [{"type": "cpa_spike", "label": "CPA 급증", "campaign": "Naver", "severity": "high",
                                    "current": 31.0, "previous": 21.0, "change_pct": 46.4}]},
           "optimization": {"ok": True, "campaigns": [
               {"campaign": "Naver", "action": "확대", "change_pct": 30.0, "current_spend": 100, "proposed_spend": 130},
               {"campaign": "Search", "action": "확대", "change_pct": 30.0, "current_spend": 100, "proposed_spend": 130}]}}
    plan = planning.action_plan(rep)
    budget = [a["target"] for a in plan if a["area"] == "예산"]
    assert budget == ["Search"]


def test_action_plan_keeps_both_target_misses():
    from adreport import planning
    t = planning.achievements({"overall": {"roas": 300, "cpa": 30}}, {"roas": 161.0, "cpa": 38.5}, {}, None)
    plan = planning.action_plan({"meta": {"currency": ""}, "targets": t})
    assert sorted(a["action"] for a in plan if a["area"] == "목표") == ["전체 CPA 목표 미달 대응 계획 수립",
                                                                      "전체 ROAS 목표 미달 대응 계획 수립"]
