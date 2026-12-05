"""광고 리포트 자동화 CLI. 모든 명령은 JSON을 출력한다 (Claude가 읽고 해석).

사용: ad-report <command> [...]   (저장소에서 직접: bin/ad-report, 또는 python -m adreport)
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pandas as pd

from . import config, html_report, ingest, mapper, optimize, planning, report, sheets, store, validate, verify, verify_eval
from .analysis import analyze


def out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _resolve_file(p: str) -> Path:
    path = Path(p)
    if not path.exists() and (config.INBOX / p).exists():
        path = config.INBOX / p
    return path


# ---- commands ----

# 데이터 요구사항 (SKILL.md·README와 같은 내용. 컬럼 이름은 자유이며 map이 자동으로 맞춘다)
DATA_REQUIREMENTS = {
    "required": {"ad_spend": "광고비 — 없으면 적재하지 않는다"},
    "strongly_recommended": {
        "date": "날짜 — 없으면 전체 합계만 가능 (주간·월간 비교, 추이, 이상 징후, 예산 재배분 불가)",
        "campaign_name 또는 platform": "분석 단위 — 둘 다 없으면 캠페인·채널별 비교 불가",
    },
    "metric_columns": {
        "revenue": "ROAS (매출/광고비)",
        "conversions": "CPA (광고비/전환), CVR (전환/클릭)",
        "clicks": "CPC (광고비/클릭), CTR·CVR",
        "impressions": "CTR (클릭/노출)",
    },
    "optional": {"ad_group": "광고그룹", "budget": "예산 초과 탐지 (또는 ad-report budgets)",
                 "그 밖의 텍스트 컬럼": "값 2~30개면 분석 구분(목표·국가·게재 위치 등)으로 자동 인식"},
}


def cmd_init(a):
    """작업 폴더 준비. 데이터·결과물·로그인 파일이 git에 올라가지 않도록 각 폴더에 .gitignore(*)를 둔다."""
    made = []
    for d in (config.INBOX, config.PROCESSED, config.DB_PATH.parent, config.REPORTS_DIR, config.SHEETS_DIR,
              config.MAPPINGS_DIR, config.SECRETS_DIR):
        d.mkdir(parents=True, exist_ok=True)
    os.chmod(config.SECRETS_DIR, 0o700)
    for d in (config.ROOT / "data", config.DB_PATH.parent, config.ROOT / "output", config.MAPPINGS_DIR, config.SECRETS_DIR):
        gi = d / ".gitignore"
        if not gi.exists():
            gi.write_text("# 광고 리포트 자동화: 광고 데이터·결과물·로그인 파일은 커밋하지 않는다\n*\n", encoding="utf-8")
            made.append(str(gi.relative_to(config.ROOT)))
    out({"ok": True, "workspace": str(config.ROOT), "gitignore_created": made,
         "next": "광고 CSV를 data/inbox/에 넣고 '마케팅 분석 시작하자'라고 말하세요. 데이터 요구사항은 doctor의 data_requirements 참고."})


def cmd_doctor(a):
    res = {"root": str(config.ROOT), "python": sys.version.split()[0], "checks": {}}
    res["checks"]["db"] = str(config.DB_PATH) if config.DB_PATH.exists() else "아직 없음 (첫 적재 시 생성)"
    res["inbox_files"] = sorted(p.name for p in config.INBOX.glob("*") if p.suffix.lower() in (".csv", ".tsv", ".txt", ".xlsx"))
    cred = config.SECRETS_DIR / "credentials.json"
    tok = config.SECRETS_DIR / "token.json"
    res["checks"]["google_credentials"] = "있음" if cred.exists() else "없음 -> docs/SETUP.md의 Google 단계 필요 (시트 기록에만 필요)"
    res["checks"]["google_token"] = "있음 (로그인 완료)" if tok.exists() else "없음 -> ad-report google-login 실행 필요"
    state = Path(os.environ.get("ADREPORT_STATE") or Path.home() / ".ad-report")
    res["checks"]["mcp_venv"] = "있음" if (state / "venv-mcp" / "bin" / "mcp-google-sheets").exists() else "없음 -> ad-report init"
    res["checks"]["discord_token"] = "있음" if (config.SECRETS_DIR / "discord_token.txt").exists() else "없음 (선택 기능)"
    res["data_requirements"] = DATA_REQUIREMENTS
    res["checks"]["npx"] = shutil.which("npx") or "없음 (filesystem MCP 사용 불가)"
    con = store.connect()
    res["datasets"] = store.list_datasets(con)
    res["spreadsheet_id"] = store.get_setting(con, "spreadsheet_id")
    out(res)


def cmd_map(a):
    path = _resolve_file(a.file)
    rf = ingest.read_csv(path)
    sug = mapper.suggest_mapping(rf.df)
    saved = mapper.load_saved(sug["header_hash"])
    res = {
        "file": str(path), "encoding": rf.encoding, "delimiter": rf.delimiter, "rows": len(rf.df),
        "columns": list(rf.df.columns), "read_notes": rf.notes,
        "preview": rf.df.head(3).astype(object).where(rf.df.head(3).notna(), None).to_dict(orient="records"),
        "suggestion": sug,
    }
    if saved:
        res["saved_mapping"] = saved
        res["hint"] = "같은 형식의 확정 매핑이 저장되어 있습니다. 그대로 쓰려면 ingest --mapping saved"
    dims = [d["source"] for d in sug["dimensions"]]
    if a.dims is not None:
        dims = [] if a.dims.strip().lower() in ("", "none") else [x.strip() for x in a.dims.split(",") if x.strip()]
        unknown = [d for d in dims if d not in rf.df.columns]
        if unknown:
            raise ValueError(f"CSV에 없는 구분 컬럼: {unknown}")
    if a.set:
        mapping = dict(sug["mapping"])
        for pair in a.set:
            src, _, std = pair.partition("=")
            mapping[src] = std or None
        dims = [d for d in dims if not mapping.get(d)]
        p = mapper.save_mapping(sug["header_hash"], mapping, list(rf.df.columns), {"dimensions": dims})
        res["dimensions"] = dims
        res["saved_to"] = str(p)
        res["final_mapping"] = mapping
        mapped = {v for v in mapping.values() if v}
        res["missing_required"] = [c for c in config.REQUIRED_COLUMNS if c not in mapped]
        res["impact"] = mapper.impact_of_missing(mapped)
    elif a.accept:
        p = mapper.save_mapping(sug["header_hash"], sug["mapping"], list(rf.df.columns), {"dimensions": dims})
        res["saved_to"] = str(p)
        res["dimensions"] = dims
    out(res)


def cmd_ingest(a):
    path = _resolve_file(a.file)
    rf = ingest.read_csv(path)
    hh = mapper.header_hash(list(rf.df.columns))
    if a.mapping in (None, "saved"):
        saved = mapper.load_saved(hh)
        if not saved:
            out({"ok": False, "reason": "확정된 매핑이 없습니다. 먼저 `map <file> --accept` 또는 `--set 원본=표준`으로 저장하세요."})
            return 2
        mapping, dims = saved["mapping"], saved.get("dimensions", [])
    else:
        saved = json.loads(Path(a.mapping).read_text(encoding="utf-8"))
        mapping, dims = saved["mapping"], saved.get("dimensions", [])
    mapper.validate_mapping(mapping, list(rf.df.columns))

    con = store.connect()
    dup = store.find_by_sha(con, rf.sha256)
    if dup and not a.replace:
        out({"ok": False, "reason": f"같은 파일이 이미 적재되어 있습니다: {dup}. 다시 적재하려면 --replace", "dataset_id": dup})
        return 2

    df, rep = validate.clean(rf.df, mapping, platform_default=a.platform, dimensions=dims)
    rep["read_notes"] = rf.notes
    if not rep.get("ok"):
        out({"ok": False, "validation": rep})
        return 2
    did = dup or store.make_dataset_id(path.name, rf.sha256)
    overlap = store.overlap_with_existing(con, df, exclude=did)
    if overlap:
        rep["warnings"].append("다른 데이터셋과 같은 날짜+캠페인 데이터가 겹칩니다 (중복 업로드 가능성): "
                               + json.dumps(overlap, ensure_ascii=False))
    store.save_dataset(con, df, dataset_id=did, source_file=path.name, sha=rf.sha256, mapping=mapping,
                       validation=rep, platform_default=a.platform, replace=bool(dup))
    moved = None
    if a.move and path.parent.resolve() == config.INBOX.resolve():
        config.PROCESSED.mkdir(parents=True, exist_ok=True)
        moved = str(shutil.move(str(path), config.PROCESSED / path.name))
    out({"ok": True, "dataset_id": did, "validation": rep, "overlap": overlap, "moved_to": moved})


def cmd_datasets(a):
    con = store.connect()
    if a.delete:
        n = store.delete_dataset(con, a.delete)
        out({"deleted": a.delete, "rows": n})
        return
    out(store.list_datasets(con))


def cmd_analyze(a):
    con = store.connect()
    th = {}
    if a.roas_drop is not None:
        th["roas_drop_pct"] = a.roas_drop
    if a.cpa_spike is not None:
        th["cpa_spike_pct"] = a.cpa_spike
    res = analyze(con, a.dataset, freq=a.freq, period=a.period, thresholds=th or None, unit=a.unit)
    if a.section:
        res = {k: res.get(k) for k in ["dataset", "period", "unit", "notes"] + a.section}
    out(res)


def cmd_optimize(a):
    con = store.connect()
    ds = store.get_dataset(con, a.dataset)
    df = store.load_frame(con, ds["dataset_id"])
    scope = "전체 기간"
    if a.start or a.end:
        s = pd.Timestamp(a.start) if a.start else df["date"].min()
        e = pd.Timestamp(a.end) if a.end else df["date"].max()
        df = df[(df["date"] >= s) & (df["date"] <= e)]
        scope = f"{s:%Y-%m-%d} ~ {e:%Y-%m-%d}"
    elif a.last_days and df["date"].notna().any():
        e = df["date"].max()
        s = e - pd.Timedelta(days=a.last_days - 1)
        df = df[df["date"] >= s]
        scope = f"{s:%Y-%m-%d} ~ {e:%Y-%m-%d} (최근 {a.last_days}일)"
    avail = set(ds["available_columns"])
    if a.unit == "auto":
        from .metrics import choose_unit, period_of
        cur = period_of(df["date"].max(), "month") if df["date"].notna().any() else None
        ukey, why = choose_unit(df, avail, cur, "auto")
    else:
        ukey, why = {"campaign": "campaign_name", "platform": "platform"}[a.unit], "사용자 지정"
    res = optimize.simulate(df, avail, change_pct=a.change_pct, shift_pct=a.shift_pct,
                            max_cut_pct=a.max_cut, max_increase_pct=a.max_increase, scope_label=scope,
                            unit=ukey or "campaign_name")
    res["unit_reason"] = why
    res["dataset_id"] = ds["dataset_id"]
    out(res)


def _work_log(a) -> list[str]:
    lines = list(a.done or [])
    if a.done_file:
        lines += [ln.strip().lstrip("-*").strip() for ln in Path(a.done_file).read_text(encoding="utf-8").splitlines()]
    return [ln for ln in lines if ln]


def cmd_report(a):
    con = store.connect()
    tg = None
    if a.target_roas is not None or a.target_cpa is not None:
        tg = {"overall": {k: v for k, v in (("roas", a.target_roas), ("cpa", a.target_cpa)) if v is not None},
              "scope": "이번 실행에서 지정"}
    rep = report.build(con, a.dataset, kind=a.kind, period=a.period, currency=a.currency or "", unit=a.unit,
                       revenue_scope=a.revenue_scope, targets=tg, work_log=_work_log(a))
    p = report.save(rep)
    narrative = p.with_suffix(".narrative.md")
    out({"report_json": str(p), "narrative_path": str(narrative),
         "next": "brief를 읽고 분석 문단을 narrative_path에 Markdown으로 작성한 뒤 html / sheets plan 실행",
         "brief": report.brief(rep)})


def _read_narrative(report_path: str, narrative_arg: str | None) -> str | None:
    p = Path(narrative_arg) if narrative_arg else Path(report_path).with_suffix(".narrative.md")
    return p.read_text(encoding="utf-8") if p.exists() else None


def _gate(rep: dict, narrative: str | None, skip: bool):
    """분석 문단 수치 검증. 차단 판정이 있으면 (None, 실패 응답)을 돌려준다."""
    if narrative is None:
        return None, None
    v = verify.verify(rep, narrative)
    if v["ok"] or skip:
        return v, None
    return v, {"ok": False, "reason": "분석 문단의 수치가 리포트 데이터와 맞지 않습니다. 문단을 고친 뒤 다시 실행하세요.",
               "verification": {k: v[k] for k in ("summary", "counts", "issues")}}


def cmd_verify(a):
    rep = report.load(a.report)
    narrative = _read_narrative(a.report, a.narrative)
    if narrative is None:
        out({"ok": False, "reason": "분석 문단 파일이 없습니다."})
        return 2
    if a.eval:
        out(verify_eval.evaluate(rep, narrative))
        return 0
    v = verify.verify(rep, narrative)
    if not a.all:
        v.pop("checked")
    out(v)
    return 0 if v["ok"] else 1


def cmd_html(a):
    rep = report.load(a.report)
    narrative = _read_narrative(a.report, a.narrative)
    v, fail = _gate(rep, narrative, a.skip_verify)
    if fail:
        out(fail)
        return 1
    path = html_report.render(rep, narrative, Path(a.out) if a.out else None,
                              verification={"summary": v["summary"]} if v else None)
    if a.open:
        subprocess.run(["open", str(path)], check=False)
    out({"ok": True, "html": str(path), "narrative_included": narrative is not None,
         **({"verification": v["summary"]} if v else {})})


def cmd_sheets(a):
    con = store.connect()
    if a.sheets_cmd == "commit":
        out(sheets.commit_run(con, a.run))
        return
    rep = report.load(a.report)
    narrative = _read_narrative(a.report, a.narrative)
    v, fail = _gate(rep, narrative, a.skip_verify)
    if fail:
        out(fail)
        return 1
    sid = a.spreadsheet or store.get_setting(con, "spreadsheet_id")
    if not sid:
        out({"ok": False, "reason": "spreadsheet_id가 없습니다. create_spreadsheet로 만든 뒤 --spreadsheet로 전달하세요."})
        return 2
    existing = json.loads(a.existing) if a.existing else None
    if isinstance(existing, dict) and "sheets" in existing:   # get_spreadsheet_info 결과를 그대로 넣은 경우
        existing = {s["title"]: s["sheetId"] for s in existing["sheets"]}
    next_rows = json.loads(a.next_rows) if a.next_rows else None
    res = sheets.plan(con, rep, narrative, sid, existing=existing, fresh=a.fresh, include_raw=not a.no_raw,
                      max_raw_rows=a.max_raw_rows, next_rows=next_rows)
    res["narrative_included"] = narrative is not None
    if v:
        res["verification"] = v["summary"]
    out(res)


def cmd_budgets(a):
    con = store.connect()
    rf = ingest.read_csv(a.file)
    df = rf.df.rename(columns=lambda c: mapper.normalize(c))
    rename = {}
    for c in df.columns:
        if c in ("campaign", "campaign_name", "캠페인", "캠페인명"):
            rename[c] = "campaign_name"
        elif c in ("month", "월", "기간"):
            rename[c] = "month"
        elif c in ("budget", "예산", "monthly_budget", "월예산"):
            rename[c] = "budget"
    df = df.rename(columns=rename)
    if not {"campaign_name", "budget"} <= set(df.columns):
        out({"ok": False, "reason": "budgets.csv에는 campaign_name(캠페인), budget(예산) 컬럼이 필요합니다. month(YYYY-MM)는 선택."})
        return 2
    if "month" not in df.columns:
        df["month"] = None
    else:
        df["month"] = pd.to_datetime(df["month"], errors="coerce").dt.strftime("%Y-%m")
    df["budget"] = validate.parse_number(df["budget"])
    df = df.dropna(subset=["budget"])
    ds = store.get_dataset(con, a.dataset)["dataset_id"] if a.dataset else None
    n = store.import_budgets(con, df[["campaign_name", "month", "budget"]], ds)
    out({"ok": True, "rows": n, "dataset_id": ds or "(모든 데이터셋 공통)"})


def cmd_targets(a):
    """목표 ROAS·CPA 등록. --name을 주면 캠페인·매체별 목표."""
    con = store.connect()
    ds = store.get_dataset(con, a.dataset)["dataset_id"] if a.dataset else None
    if a.clear or a.roas is not None or a.cpa is not None:
        if a.roas is not None and a.roas <= 0 or a.cpa is not None and a.cpa <= 0:
            out({"ok": False, "reason": "목표값은 0보다 커야 합니다."})
            return 2
        planning.save_targets(con, ds, roas=a.roas, cpa=a.cpa, name=a.name, clear=a.clear)
    t = planning.load_targets(con, ds)
    out({"ok": True, "dataset_id": ds or "(모든 데이터셋 공통)", "targets": t or None,
         "note": "ROAS는 % 단위(300 = 300%), CPA는 금액. 리포트를 다시 만들면 달성률이 반영됩니다."})


def cmd_query(a):
    sql = a.sql.strip().rstrip(";")
    if not sql.lower().startswith(("select", "with")):
        out({"ok": False, "reason": "읽기 전용: SELECT/WITH 쿼리만 허용합니다."})
        return 2
    con = sqlite3.connect(f"file:{config.DB_PATH}?mode=ro", uri=True)
    df = pd.read_sql(sql, con)
    out({"rows": len(df), "data": df.head(a.limit).astype(object).where(df.head(a.limit).notna(), None).to_dict(orient="records")})


def cmd_export(a):
    """Google Sheets를 쓸 수 없을 때 보고서 표를 CSV로 저장."""
    rep = report.load(a.report)
    base = Path(a.report).with_suffix("")
    files = {}
    for key in ("campaigns", "platforms", "trend"):
        if rep.get(key):
            f = Path(f"{base}_{key}.csv")
            pd.DataFrame(rep[key]).to_csv(f, index=False, encoding="utf-8-sig")
            files[key] = str(f)
    extra = {"creatives": (rep.get("creatives") or {}).get("rows"), "targets": (rep.get("targets") or {}).get("rows"),
             "action_plan": rep.get("action_plan")}
    for key, rows in extra.items():
        if rows:
            f = Path(f"{base}_{key}.csv")
            pd.DataFrame(rows).to_csv(f, index=False, encoding="utf-8-sig")
            files[key] = str(f)
    if rep["optimization"].get("ok"):
        f = Path(f"{base}_budget.csv")
        pd.DataFrame(rep["optimization"]["campaigns"]).to_csv(f, index=False, encoding="utf-8-sig")
        files["budget"] = str(f)
    out({"ok": True, "files": files})


def cmd_config(a):
    con = store.connect()
    if a.value is not None:
        store.set_setting(con, a.key, a.value or None)
    out({a.key: store.get_setting(con, a.key)})


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ad-report", description="광고 성과 분석·리포트 자동화")
    sp = p.add_subparsers(dest="cmd", required=True)

    sp.add_parser("init", help="작업 폴더 준비").set_defaults(fn=cmd_init)
    sp.add_parser("doctor", help="환경 점검").set_defaults(fn=cmd_doctor)

    s = sp.add_parser("map", help="컬럼 매핑 제안/확정")
    s.add_argument("file")
    s.add_argument("--set", nargs="*", help="원본=표준 (표준을 비우면 매핑 해제). 지정하면 확정 매핑으로 저장")
    s.add_argument("--accept", action="store_true", help="제안을 그대로 확정 저장")
    s.add_argument("--dims", help="분석 구분으로 쓸 원본 컬럼 (쉼표 구분, 'none'이면 사용 안 함). 생략하면 자동 제안")
    s.set_defaults(fn=cmd_map)

    s = sp.add_parser("ingest", help="검증·정제 후 SQLite 적재")
    s.add_argument("file")
    s.add_argument("--mapping", default="saved", help="'saved'(기본) 또는 매핑 JSON 경로")
    s.add_argument("--platform", help="플랫폼 컬럼이 없을 때 지정 (예: 'Meta Ads')")
    s.add_argument("--replace", action="store_true", help="같은 파일이 이미 있으면 교체")
    s.add_argument("--move", action="store_true", help="적재 후 inbox -> processed 로 이동")
    s.set_defaults(fn=cmd_ingest)

    s = sp.add_parser("datasets", help="데이터셋 목록/삭제")
    s.add_argument("--delete")
    s.set_defaults(fn=cmd_datasets)

    s = sp.add_parser("analyze", help="성과 분석")
    s.add_argument("--dataset")
    s.add_argument("--freq", choices=["week", "month"])
    s.add_argument("--period", help="latest(기본), 2025-05, 2025-W21, 2025-05-19")
    s.add_argument("--roas-drop", type=float)
    s.add_argument("--cpa-spike", type=float)
    s.add_argument("--section", nargs="*", help="일부만 출력: overall current change_pct by_campaign by_platform trend anomalies segments")
    s.add_argument("--unit", choices=["auto", "campaign", "platform"], default="auto",
                   help="이상 징후·분류·예산 재배분 단위 (auto: 캠페인이 기간을 넘어 이어지지 않으면 채널)")
    s.set_defaults(fn=cmd_analyze)

    s = sp.add_parser("optimize", help="예산 재배분 시뮬레이션")
    s.add_argument("--dataset")
    s.add_argument("--change-pct", type=float, default=0.0, help="총예산 증감률 (-20 = 20%% 축소, 0 = 재배분)")
    s.add_argument("--shift-pct", type=float, default=20.0, help="재배분 시 옮길 비중 (총액 대비 %%)")
    s.add_argument("--max-cut", type=float, default=50.0)
    s.add_argument("--max-increase", type=float, default=30.0)
    s.add_argument("--start")
    s.add_argument("--end")
    s.add_argument("--last-days", type=int, default=90, help="기준 데이터 기간 (기본 최근 90일, --start/--end가 우선)")
    s.add_argument("--unit", choices=["auto", "campaign", "platform"], default="auto",
                   help="이상 징후·분류·예산 재배분 단위 (auto: 캠페인이 기간을 넘어 이어지지 않으면 채널)")
    s.set_defaults(fn=cmd_optimize)

    s = sp.add_parser("report", help="주간/월간 보고서 데이터 생성")
    s.add_argument("--dataset")
    s.add_argument("--kind", choices=["weekly", "monthly"], default="monthly")
    s.add_argument("--period")
    s.add_argument("--currency", help="표시용 통화 기호 (예: ₩, $)")
    s.add_argument("--unit", choices=["auto", "campaign", "platform"], default="auto",
                   help="이상 징후·분류·예산 재배분 단위 (auto: 캠페인이 기간을 넘어 이어지지 않으면 채널)")
    s.add_argument("--revenue-scope", choices=["auto", "off"], default="auto",
                   help="auto: 매출이 구조적으로 없는 그룹(예: 인지도 목표)을 효율 분석에서 제외")
    s.add_argument("--target-roas", type=float, help="이번 리포트에만 쓸 목표 ROAS(%%). 저장하려면 targets 명령")
    s.add_argument("--target-cpa", type=float, help="이번 리포트에만 쓸 목표 CPA")
    s.add_argument("--done", action="append", help="이번 기간에 한 일 (여러 번 지정 가능)")
    s.add_argument("--done-file", help="이번 기간에 한 일을 한 줄씩 적은 파일")
    s.set_defaults(fn=cmd_report)

    s = sp.add_parser("html", help="HTML 보고서 생성")
    s.add_argument("--report", required=True)
    s.add_argument("--narrative")
    s.add_argument("--out")
    s.add_argument("--open", action="store_true")
    s.add_argument("--skip-verify", action="store_true", help="수치 검증 실패를 무시 (권장하지 않음)")
    s.set_defaults(fn=cmd_html)

    s = sp.add_parser("verify", help="분석 문단의 수치를 리포트 데이터와 대조")
    s.add_argument("--report", required=True)
    s.add_argument("--narrative")
    s.add_argument("--all", action="store_true", help="일치한 숫자까지 모두 출력")
    s.add_argument("--eval", action="store_true", help="오류를 넣어 검출률 측정")
    s.set_defaults(fn=cmd_verify)

    s = sp.add_parser("sheets", help="Google Sheets 기록 계획/완료 처리")
    ssp = s.add_subparsers(dest="sheets_cmd", required=True)
    t = ssp.add_parser("plan")
    t.add_argument("--report", required=True)
    t.add_argument("--narrative")
    t.add_argument("--spreadsheet")
    t.add_argument("--existing", help="실제 탭 목록 JSON {이름: sheetId} 또는 get_spreadsheet_info 결과")
    t.add_argument("--next-rows", help="탭별 다음 쓰기 행 JSON {\"Campaign_Data\": 1002}")
    t.add_argument("--fresh", action="store_true", help="새 스프레드시트: 기본 시트(sheetId 0) 삭제")
    t.add_argument("--no-raw", action="store_true", help="Campaign_Data(원본) 기록 생략")
    t.add_argument("--max-raw-rows", type=int, default=5000)
    t.add_argument("--skip-verify", action="store_true", help="수치 검증 실패를 무시 (권장하지 않음)")
    t.set_defaults(fn=cmd_sheets)
    t = ssp.add_parser("commit")
    t.add_argument("--run", required=True)
    t.set_defaults(fn=cmd_sheets)

    s = sp.add_parser("budgets", help="캠페인 예산 등록 (budgets.csv)")
    s.add_argument("file")
    s.add_argument("--dataset")
    s.set_defaults(fn=cmd_budgets)

    s = sp.add_parser("targets", help="목표 ROAS·CPA 등록/조회 (목표 대비 달성률)")
    s.add_argument("--roas", type=float, help="목표 ROAS(%%), 예: 300")
    s.add_argument("--cpa", type=float, help="목표 CPA, 예: 20")
    s.add_argument("--name", help="캠페인 또는 매체 이름 (없으면 전체 목표)")
    s.add_argument("--dataset", help="이 데이터셋에만 적용 (없으면 모든 데이터셋 공통)")
    s.add_argument("--clear", action="store_true", help="목표 삭제")
    s.set_defaults(fn=cmd_targets)

    s = sp.add_parser("query", help="읽기 전용 SQL")
    s.add_argument("sql")
    s.add_argument("--limit", type=int, default=200)
    s.set_defaults(fn=cmd_query)

    s = sp.add_parser("export", help="보고서 표를 CSV로 저장 (Sheets 대체)")
    s.add_argument("--report", required=True)
    s.set_defaults(fn=cmd_export)

    s = sp.add_parser("config", help="설정 조회/변경")
    s.add_argument("key")
    s.add_argument("value", nargs="?")
    s.set_defaults(fn=cmd_config)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args) or 0
    except (FileNotFoundError, LookupError, ValueError) as e:
        out({"ok": False, "error": type(e).__name__, "reason": str(e)})
        return 2
